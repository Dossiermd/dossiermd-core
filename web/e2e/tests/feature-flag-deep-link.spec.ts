import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import { API_URL, asUser, registerFreshUser, signIn, trustServerKeys, type FreshUser } from "./helpers";

// Real fictional stack only: genetics/documents/labs/lab_extraction enabled, billing off,
// demo enabled and seeded, plus the ordinary viewer fixture described in e2e/README.md.
// Flag bodies are overridden; one member's first lab-panels response is held unchanged.
// The genetics failure switches transport offline on its first read, after flags resolve.
// Inbox history is deliberately core; receiving-off must not remove an owned Inbox.
const availabilityError = "Couldn't check whether this page is available. Try again.";
const apiPath = (suffix: string) => new URL(`${API_URL}${suffix}`).pathname;
function barrier() {
  let release!: () => void;
  const promise = new Promise<void>(resolve => { release = resolve; });
  return { promise, release };
}

async function flagControl(page: Page, familyId: string, overrides: Record<string, boolean> = {}) {
  let next = { ...barrier(), arrived: barrier(), overrides, fail: false };
  await page.route("**/feature-flags?**", async route => {
    const turn = next;
    expect(new URL(route.request().url()).searchParams.get("family_id")).toBe(familyId);
    const response = await route.fetch();
    expect(response.status()).toBe(200);
    const flags: Record<string, boolean> = await response.json();
    for (const key of ["documents", "labs", "genetics", "email_in", "lab_extraction"]) {
      expect(typeof flags[key], `complete server map: ${key}`).toBe("boolean");
    }
    turn.arrived.release();
    await turn.promise;
    if (turn.fail) await route.fulfill({ status: 503, contentType: "application/json", json: { detail: "Synthetic availability failure" } });
    else await route.fulfill({ response, json: { ...flags, ...turn.overrides } });
  });
  return {
    get turn() { return next; },
    hold(overrides: Record<string, boolean>, fail = false) {
      next = { ...barrier(), arrived: barrier(), overrides, fail };
      return next;
    },
  };
}

function watchReads(page: Page, familyId: string) {
  const calls: { method: string; path: string; member: string | null }[] = [];
  const family = apiPath(`/families/${familyId}`);
  page.on("request", request => {
    if (request.isNavigationRequest() && request.frame() === page.mainFrame()) calls.length = 0;
    const url = new URL(request.url());
    if (url.pathname.startsWith(`${family}/`)) calls.push({ method: request.method(), path: url.pathname.slice(family.length), member: url.searchParams.get("member_id") });
  });
  return {
    calls,
    count: (path: string, method = "GET") => calls.filter(call => call.path === path && call.method === method).length,
    previews: () => calls.filter(call => /\/(?:extract|lab-extract)$/.test(call.path)),
    writes: () => calls.filter(call => !["GET", "HEAD", "OPTIONS"].includes(call.method) && !/\/(?:extract|lab-extract)$/.test(call.path)),
  };
}
async function keyboardActivate(page: Page, control: Locator) {
  await page.evaluate(() => (document.activeElement as HTMLElement)?.blur());
  for (let n = 0; n < 100; n++) {
    await page.keyboard.press("Tab");
    if (await control.evaluate(node => node === document.activeElement)) break;
  }
  await expect(control).toBeFocused();
  await page.keyboard.press("Enter");
}
async function captureStates(page: Page, name: string) {
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    for (const scale of [100, 200]) {
      await page.evaluate(size => { document.documentElement.style.fontSize = `${size}%`; }, scale);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      await page.screenshot({ path: test.info().outputPath(`${name}-${width}-${scale}.png`), fullPage: true });
    }
  }
  await page.evaluate(() => { document.documentElement.style.fontSize = ""; });
}
async function requireServerFlags(request: APIRequestContext, user: FreshUser, keys: string[]) {
  const response = await asUser(request, user).get(`/feature-flags?family_id=${user.familyId}`);
  expect(response.status()).toBe(200);
  const flags = await response.json();
  for (const key of keys) expect(flags[key], `Fictional stack must enable ${key}; client overrides do not grant server authority`).toBe(true);
}
async function uploadText(request: APIRequestContext, user: FreshUser) {
  const response = await asUser(request, user).post(`/families/${user.familyId}/documents`, {
    multipart: {
      member_id: user.selfMemberId, document_type: "lab_report", document_date: "2026-10-16",
      exclude_from_processing: "false",
      file: { name: "flag-synthetic.txt", mimeType: "text/plain", buffer: Buffer.from("Weight 71 kg\nHaemoglobin 135 g/L\n") },
    },
  });
  expect(response.status()).toBe(201);
  const [doc] = await response.json();
  await expect.poll(async () => {
    const metadata = await asUser(request, user).get(`/families/${user.familyId}/documents/${doc.id}`);
    expect(metadata.status()).toBe(200);
    const current = await metadata.json();
    expect(current.exclude_from_processing).toBe(false);
    return current.parse_status === "parsed" && ["clean", "not_scanned"].includes(current.scan_status);
  }, { timeout: 60_000 }).toBe(true);
  return doc.id as string;
}

// One read-only account avoids exhausting the real registration limiter. Each test still
// gets Playwright's fresh browser context and signs in through the real UI. The hidden
// preference test uses its own account; no test depends on another test's browser/cache.
let reader: FreshUser;
let uploader: FreshUser;
test.beforeAll(async ({ request }) => {
  reader = await registerFreshUser(request, "Flag Readiness");
  await requireServerFlags(request, reader, ["documents", "labs", "genetics", "lab_extraction"]);
  uploader = await registerFreshUser(request, "Flag Extraction");
  await requireServerFlags(request, uploader, ["documents", "labs", "lab_extraction"]);
});

async function signInReader(page: Page, user = reader) {
  // The fresh-context helper accepts a first-login disclaimer unconditionally. This
  // account is reused only for reads, so subsequent contexts use its confirmed receipt.
  const me = await asUser(page.request, user).get(`/me`);
  expect(me.status()).toBe(200);
  if (!(await me.json()).disclaimer_acknowledged_at) return signIn(page, user);
  await page.goto("/login");
  await page.getByLabel("Email", { exact: true }).fill(user.email);
  await page.getByLabel("Password", { exact: true }).fill(user.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  const chrome = page.getByRole("button", { name: "Quick add" });
  await trustServerKeys(page, chrome);
  await expect(chrome).toBeVisible();
}

for (const receiving of [true, false]) {
  test(`cold Inbox retains its URL with receiving ${receiving ? "enabled" : "disabled"}`, async ({ page }) => {
    await signInReader(page);
    const flags = await flagControl(page, reader.familyId, { email_in: receiving });
    const reads = watchReads(page, reader.familyId);
    await page.goto("/inbox?source=s07#ready");
    await flags.turn.arrived.promise;
    await expect(page.getByRole("heading", { name: "Inbox", exact: true })).toBeVisible();
    await expect(page).toHaveURL(/\/inbox\?source=s07#ready$/);
    expect(reads.count("/inbox")).toBe(0);
    expect(reads.count("/inbox/counts")).toBe(0);
    flags.turn.release();
    await expect.poll(() => reads.count("/inbox")).toBe(1);
    await expect(page.getByText("Nothing to file", { exact: true })).toBeVisible();
    await expect(page).toHaveURL(/\/inbox\?source=s07#ready$/);
    if (receiving) await expect.poll(() => reads.count("/inbox/counts")).toBe(1);
    else expect(reads.count("/inbox/counts")).toBe(0);
  });
}

for (const enabled of [true, false]) {
  test(`cold Documents ${enabled ? "mounts once" : "redirects only after resolution"}`, async ({ page }) => {
    await signInReader(page);
    const flags = await flagControl(page, reader.familyId, { documents: enabled });
    const reads = watchReads(page, reader.familyId);
    await page.goto("/documents?source=s07#ready");
    await flags.turn.arrived.promise;
    await expect(page.getByRole("status").filter({ hasText: "Checking page availability" })).toBeVisible();
    await expect(page).toHaveURL(/\/documents\?source=s07#ready$/);
    expect(reads.count("/documents")).toBe(0);
    if (!enabled) await captureStates(page, "pending");
    flags.turn.release();
    if (enabled) {
      await expect(page.getByRole("heading", { name: "Documents", exact: true })).toBeVisible();
      // Documents owns the normal list and the independent years list.
      await expect.poll(() => reads.count("/documents")).toBe(2);
      await expect(page).toHaveURL(/\/documents\?source=s07#ready$/);
    } else {
      await expect(page).toHaveURL(/\/$/);
      expect(reads.count("/documents")).toBe(0);
    }
  });
}

test("initial availability error preserves query/hash and keyboard Retry resolves it", async ({ page }) => {
  await signInReader(page);
  const flags = await flagControl(page, reader.familyId, { documents: true });
  flags.turn.fail = true;
  const reads = watchReads(page, reader.familyId);
  await page.goto("/documents?source=s07#retry");
  await flags.turn.arrived.promise;
  flags.turn.release();
  await expect(page.getByText(availabilityError, { exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\/documents\?source=s07#retry$/);
  expect(reads.count("/documents")).toBe(0);
  await captureStates(page, "availability-error");
  const retry = flags.hold({ documents: true });
  await keyboardActivate(page, page.getByRole("button", { name: "Try again", exact: true }));
  await retry.arrived.promise;
  expect(reads.count("/documents")).toBe(0);
  retry.release();
  await expect(page.getByRole("heading", { name: "Documents", exact: true })).toBeVisible();
  await expect(page.getByText(availabilityError, { exact: true })).toHaveCount(0);
  await expect(page).toHaveURL(/\/documents\?source=s07#retry$/);
});

test("self-hidden Documents restores through the canonical visibility writer", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Flag Recovery");
  const hidden = await asUser(request, user).patch(`/me`, { data: { hidden_features: ["documents"] } });
  expect(hidden.status()).toBe(200);
  await signIn(page, user);
  const flags = await flagControl(page, user.familyId, { documents: true });
  const reads = watchReads(page, user.familyId);
  await page.goto("/documents?source=s07#hidden");
  await flags.turn.arrived.promise;
  expect(reads.count("/documents")).toBe(0);
  flags.turn.release();
  await expect(page.getByText("Documents is switched off", { exact: true })).toBeVisible();
  expect(reads.count("/documents")).toBe(0);
  await captureStates(page, "self-hidden");
  const saved = page.waitForResponse(response => new URL(response.url()).pathname === apiPath("/me") && response.request().method() === "PATCH");
  await keyboardActivate(page, page.getByRole("button", { name: "Turn Documents on", exact: true }));
  expect((await saved).status()).toBe(200);
  await expect(page.getByRole("heading", { name: "Documents", exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\/documents\?source=s07#hidden$/);
  const me = await asUser(request, user).get(`/me`);
  expect((await me.json()).hidden_features).not.toContain("documents");
});

for (const enabled of [true, false]) {
  test(`Person starts ${enabled ? "one" : "zero"} genetics reads after pending resolves`, async ({ page }) => {
    await signInReader(page);
    const flags = await flagControl(page, reader.familyId, { genetics: enabled });
    const reads = watchReads(page, reader.familyId);
    await page.goto(`/people/${reader.selfMemberId}?source=s07#genetics`);
    await flags.turn.arrived.promise;
    await expect(page.getByRole("heading", { name: reader.displayName, exact: true })).toBeVisible();
    expect(reads.count("/genetic-variants")).toBe(0);
    const coreRead = page.waitForResponse(response => new URL(response.url()).pathname === apiPath(`/families/${reader.familyId}/records`) && response.status() === 200);
    flags.turn.release();
    await coreRead;
    if (enabled) {
      await expect.poll(() => reads.count("/genetic-variants")).toBe(1);
      expect(reads.calls.find(call => call.path === "/genetic-variants")?.member).toBe(reader.selfMemberId);
    } else {
      await expect(page.locator("#records")).toBeAttached();
      await expect(page.locator("#genetics")).toHaveCount(0);
      expect(reads.count("/genetic-variants")).toBe(0);
    }
    expect(reads.writes()).toEqual([]);
  });
}

test("enabled genetics Retry sends one read and reconnect recovers a real empty success", async ({ page, context }) => {
  await signInReader(page);
  const flags = await flagControl(page, reader.familyId, { genetics: true });
  const reads = watchReads(page, reader.familyId);
  const geneticsPath = apiPath(`/families/${reader.familyId}/genetic-variants`);
  const resolvedFlags = page.waitForResponse(response => new URL(response.url()).pathname === apiPath("/feature-flags"));
  // Let the complete flag answer reach the browser online. Only the first genetics
  // request switches transport offline, then continues unchanged into the real failure.
  await page.route(url => url.pathname === geneticsPath && url.searchParams.get("member_id") === reader.selfMemberId, async route => {
    expect(await (await resolvedFlags).finished()).toBeNull();
    await context.setOffline(true);
    await route.continue();
  }, { times: 1 });
  await page.goto(`/people/${reader.selfMemberId}?source=s07#genetics`);
  await flags.turn.arrived.promise;
  await expect(page.getByRole("heading", { name: reader.displayName, exact: true })).toBeVisible();
  flags.turn.release();
  const failure = page.getByText("Couldn't load genetics information", { exact: true });
  await expect(failure).toBeVisible();
  await expect(page.locator("#genetics").getByRole("button", { name: "Try again", exact: true })).toBeVisible();
  expect(reads.count("/genetic-variants")).toBe(1);
  await captureStates(page, "genetics-error");
  const beforeRetry = reads.count("/genetic-variants");
  const retryFailed = page.waitForEvent("requestfailed", request => new URL(request.url()).pathname === geneticsPath);
  await page.locator("#genetics").getByRole("button", { name: "Try again", exact: true }).click();
  await expect.poll(() => reads.count("/genetic-variants")).toBe(beforeRetry + 1);
  await retryFailed;
  await expect(failure).toBeVisible();
  const recovered = page.waitForResponse(response => new URL(response.url()).pathname === apiPath(`/families/${reader.familyId}/genetic-variants`) && response.status() === 200);
  await context.setOffline(false);
  expect(await (await recovered).json()).toEqual([]);
  await expect(failure).toHaveCount(0);
  await expect(page.locator("#genetics").getByRole("link", { name: "View all" })).toHaveCount(0);
  await expect(page).toHaveURL(new RegExp(`/people/${reader.selfMemberId}\\?source=s07#genetics$`));
});

for (const enabled of [true, false]) {
  test(`extraction pending then ${enabled ? "enabled previews once" : "off never previews"}`, async ({ page, request }) => {
    const docId = await uploadText(request, uploader);
    await signInReader(page, uploader);
    const flags = await flagControl(page, uploader.familyId, { documents: true, labs: true, lab_extraction: enabled });
    const reads = watchReads(page, uploader.familyId);
    await page.goto(`/documents/extract?doc=${docId}#review`);
    await flags.turn.arrived.promise;
    await expect(page.getByRole("status").filter({ hasText: "Checking page availability" })).toBeVisible();
    expect(reads.previews()).toEqual([]);
    await expect(page).toHaveURL(new RegExp(`/documents/extract\\?doc=${docId}#review$`));
    flags.turn.release();
    if (enabled) {
      await expect(page.getByRole("button", { name: "Refresh suggestions", exact: true })).toBeEnabled();
      await expect.poll(() => reads.count(`/documents/${docId}/extract`, "POST")).toBe(1);
      await expect.poll(() => reads.count(`/documents/${docId}/lab-extract`, "POST")).toBe(1);
    } else {
      await expect(page).toHaveURL(/\/$/);
      expect(reads.previews()).toEqual([]);
    }
    expect(reads.writes()).toEqual([]);
  });
}

test("mid-session extraction off retires Refresh suggestions and manual preview callbacks", async ({ page, request }) => {
  const docId = await uploadText(request, uploader);
  await signInReader(page, uploader);
  await page.clock.install();
  const flags = await flagControl(page, uploader.familyId, { documents: true, labs: true, lab_extraction: true });
  flags.turn.release();
  const reads = watchReads(page, uploader.familyId);
  const panels = { ...barrier(), arrived: barrier() };
  await page.route(url => url.pathname === apiPath(`/families/${uploader.familyId}/lab-panels`)
    && url.searchParams.get("member_id") === uploader.selfMemberId, async route => {
    const response = await route.fetch();
    expect(response.status()).toBe(200);
    panels.arrived.release();
    await panels.promise;
    await route.fulfill({ response });
  }, { times: 1 });
  const previews = ["extract", "lab-extract"].map(suffix => page.waitForResponse(response =>
    new URL(response.url()).pathname === apiPath(`/families/${uploader.familyId}/documents/${docId}/${suffix}`)));
  await page.goto(`/documents/extract?doc=${docId}#review`);
  for (const response of previews) expect((await response).status()).toBe(200);
  await expect(page.getByRole("button", { name: "Refresh suggestions", exact: true })).toBeEnabled();
  await expect.poll(() => reads.previews().length).toBe(2);
  await panels.arrived.promise;
  await expect(page.getByRole("button", { name: "Extract lab results", exact: true })).toHaveCount(0);
  panels.release();
  // Preview completion does not imply the independent saved-panels read has settled.
  await expect(page.getByRole("button", { name: "Refresh suggestions", exact: true })).toBeEnabled();
  await expect(page.getByRole("button", { name: "Extract lab results", exact: true })).toBeEnabled();
  // Keep the actual handlers from this mounted page, just as a queued click would.
  const handlers = await page.evaluateHandle(() => Array.from(document.querySelectorAll("button"))
    .filter(node => /^(Refresh suggestions|Extract lab results)$/.test(node.textContent?.trim() ?? ""))
    .map(node => (node as unknown as Record<string, { onClick: () => unknown }>)[Object.keys(node).find(key => key.startsWith("__reactProps$"))!].onClick));
  expect(await handlers.evaluate(callbacks => callbacks.length)).toBe(2);
  const recheck = flags.hold({ documents: true, labs: true, lab_extraction: false });
  await page.clock.fastForward(300_001);
  await recheck.arrived.promise;
  // L1 keeps the confirmed page while the new answer is held.
  await expect(page.getByRole("button", { name: "Refresh suggestions", exact: true })).toBeEnabled();
  const homePanels = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === apiPath(`/families/${uploader.familyId}/lab-panels`) && !url.searchParams.has("member_id");
  });
  recheck.release();
  await expect(page).toHaveURL(/\/$/);
  expect((await homePanels).status()).toBe(200);
  const before = reads.previews().length;
  await handlers.evaluate(async callbacks => { for (const callback of callbacks) await callback(); });
  expect(reads.previews()).toHaveLength(before);
  expect(reads.writes()).toEqual([]);
  const enabledAgain = flags.hold({ documents: true, labs: true, lab_extraction: true });
  await page.clock.fastForward(300_001);
  await enabledAgain.arrived.promise;
  const answer = page.waitForResponse(response => new URL(response.url()).pathname === apiPath("/feature-flags"));
  enabledAgain.release();
  await answer;
  // Navigate through the existing router without reloading the JS realm: the old
  // handlers must remain retired even when a new review owner mounts in this provider.
  await page.evaluate(path => { history.pushState(null, "", path); dispatchEvent(new PopStateEvent("popstate")); },
    `/documents/extract?doc=${docId}#review`);
  await expect(page.getByRole("button", { name: "Refresh suggestions", exact: true })).toBeEnabled();
  await expect.poll(() => reads.previews().length).toBe(before + 2);
  await handlers.evaluate(async callbacks => { for (const callback of callbacks) await callback(); });
  expect(reads.previews()).toHaveLength(before + 2);
  expect(reads.writes()).toEqual([]);
  await handlers.dispose();
});

async function enterDemo(page: Page) {
  const meResponse = page.waitForResponse(response => new URL(response.url()).pathname === apiPath("/me") && response.status() === 200);
  await page.goto("/demo");
  await page.getByRole("button", { name: "Open the demo", exact: true }).click();
  const me = await (await meResponse).json();
  expect(me.is_demo).toBe(true);
  const family = me.units.find((unit: { is_personal: boolean }) => unit.is_personal) ?? me.units[0];
  expect(family.role).toBe("viewer");
  await expect(page.getByRole("dialog", { name: "Before you start" })).toHaveCount(0);
  await expect(page).toHaveURL(/\/$/);
  return family.id as string;
}
for (const enabled of [true, false]) {
  test(`demo Documents follows resolved ${enabled ? "on" : "off"} policy`, async ({ page }) => {
    const familyId = await enterDemo(page);
    const flags = await flagControl(page, familyId, { documents: enabled });
    const reads = watchReads(page, familyId);
    await page.goto("/documents?source=s07-demo#ready");
    await flags.turn.arrived.promise;
    await expect(page.getByRole("status").filter({ hasText: "Checking page availability" })).toBeVisible();
    await expect(page).toHaveURL(/\/documents\?source=s07-demo#ready$/);
    expect(reads.count("/documents")).toBe(0);
    flags.turn.release();
    if (enabled) {
      await expect(page.getByRole("heading", { name: "Documents", exact: true })).toBeVisible();
      await expect.poll(() => reads.count("/documents")).toBeGreaterThanOrEqual(2);
    } else await expect(page).toHaveURL(/\/$/);
    expect(reads.writes()).toEqual([]);
  });
}

test("ordinary viewer previews another person's document and cannot save or import", async ({ page }) => {
  // Invitation acceptance needs real inbox proof, even with signup verification off.
  // Use an owner-prepared ordinary viewer; never turn the demo account into one.
  const fixture = {
    email: process.env.E2E_FLAG_VIEWER_EMAIL,
    password: process.env.E2E_FLAG_VIEWER_PASSWORD,
    memberId: process.env.E2E_FLAG_DOCUMENT_MEMBER_ID,
    documentId: process.env.E2E_FLAG_DOCUMENT_ID,
  };
  expect(Object.values(fixture).every(Boolean), "Prepare the ordinary viewer fixture in web/e2e/README.md").toBe(true);
  await page.goto("/login");
  await page.getByLabel("Email", { exact: true }).fill(fixture.email!);
  await page.getByLabel("Password", { exact: true }).fill(fixture.password!);
  const meResponse = page.waitForResponse(response => new URL(response.url()).pathname === apiPath("/me") && response.status() === 200);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  const me = await (await meResponse).json();
  expect(me.is_demo, "Both previews require an ordinary viewer, not the demo identity").toBe(false);
  expect(me.units).toHaveLength(1);
  const family = me.units[0];
  expect(family.role).toBe("viewer");
  expect(["done", "skipped"]).toContain(me.onboarding.welcome);
  expect(Boolean(me.disclaimer_acknowledged_at), "Accept the disclaimer when preparing the fixture").toBe(true);
  await expect(page).toHaveURL(/\/$/);
  const familyId = family.id as string;
  const members = page.waitForResponse(response => new URL(response.url()).pathname === apiPath(`/families/${familyId}/members`) && response.status() === 200);
  const documents = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === apiPath(`/families/${familyId}/documents`) &&
      url.searchParams.get("member_id") === fixture.memberId &&
      url.searchParams.get("ungrouped") === "true" && !url.searchParams.has("year") && response.status() === 200;
  });
  await page.goto(`/documents?member=${fixture.memberId}`);
  const people = await (await members).json();
  expect(people.some((person: { user_id: string | null }) => person.user_id === me.id), "The fixture viewer needs their own person, distinct from the document owner").toBe(true);
  const owner = people.find((person: { id: string }) => person.id === fixture.memberId);
  expect(owner, "The document owner must belong to the viewer's family").toBeDefined();
  expect(owner.user_id).not.toBe(me.id);
  const rows = await (await documents).json();
  const doc = rows.find((row: { id: string }) => row.id === fixture.documentId);
  expect(doc, "The selected owner must have the fixture document in their list").toBeDefined();
  expect(doc.member_id).toBe(fixture.memberId);
  expect(doc.content_type).toBe("text/plain");
  expect(doc.parse_status).toBe("parsed");
  expect(["clean", "not_scanned"]).toContain(doc.scan_status);
  expect(doc.exclude_from_processing).toBe(false);
  expect(doc.collection_id).toBeNull();
  const flags = await flagControl(page, familyId, { documents: true, labs: true, lab_extraction: true });
  const reads = watchReads(page, familyId);
  await page.goto(`/documents/extract?doc=${doc.id}&member=${fixture.memberId}#viewer`);
  await flags.turn.arrived.promise;
  expect(reads.previews()).toEqual([]);
  const responses = ["extract", "lab-extract"].map(suffix => page.waitForResponse(response =>
    new URL(response.url()).pathname === apiPath(`/families/${familyId}/documents/${doc.id}/${suffix}`)));
  flags.turn.release();
  for (const response of responses) {
    const preview = await response;
    expect(preview.status()).toBe(200);
    const body = await preview.json();
    expect(body.member_id).toBe(fixture.memberId);
    expect(body.candidates.length).toBeGreaterThan(0);
  }
  await expect(page.getByRole("button", { name: "Refresh suggestions", exact: true })).toBeEnabled();
  await expect.poll(() => reads.count(`/documents/${doc.id}/extract`, "POST")).toBe(1);
  await expect.poll(() => reads.count(`/documents/${doc.id}/lab-extract`, "POST")).toBe(1);
  await expect(page.getByRole("button", { name: /^(Import .* reading|Save results|Mark review complete|Reopen review|Add lab results by hand)/ })).toHaveCount(0);
  const rescans = ["extract", "lab-extract"].map(suffix => page.waitForResponse(response =>
    new URL(response.url()).pathname === apiPath(`/families/${familyId}/documents/${doc.id}/${suffix}`)));
  await page.getByRole("button", { name: "Refresh suggestions", exact: true }).click();
  for (const response of rescans) expect((await response).status()).toBe(200);
  await expect.poll(() => reads.count(`/documents/${doc.id}/extract`, "POST")).toBe(2);
  await expect.poll(() => reads.count(`/documents/${doc.id}/lab-extract`, "POST")).toBe(2);
  expect(reads.writes()).toEqual([]);
});
