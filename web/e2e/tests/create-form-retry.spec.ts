import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import { asUser, passwordProof, registerFreshUser, signIn, type FreshUser } from "./helpers";

// A create whose answer is lost: the server commits it, the browser never hears back. Retry must
// send the same key and body, and the server must answer with the first result, so exactly one item
// exists. Each case forwards the real request, and only then drops the answer. Fictional data only.
// Measurement creates have the same proof in quick-add-reading and measurement-back-entry.

const LOST = "We couldn't confirm whether this was saved. Your details are still here.";

/**
 * Intercept `POST`s to `path`: the first is committed by the real server, then held until
 * `loseAnswer()` drops its answer; every later one is answered normally.
 */
async function loseFirstAnswer(page: Page, path: string, status: number) {
  const sent: { key: string | undefined; body: string }[] = [];
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  let committed = () => {};
  const firstCommitted = new Promise<void>((resolve) => { committed = resolve; });
  await page.route((url) => url.pathname === path, async (route) => {
    const request = route.request();
    if (request.method() !== "POST") { await route.fallback(); return; }
    // A multipart body's boundary is chosen per request; the parts are what must not change.
    const boundary = /boundary=(\S+)/.exec(request.headers()["content-type"] ?? "")?.[1];
    const body = request.postDataBuffer()?.toString("latin1") ?? "";
    const response = await route.fetch();
    // The server asked for a wider vault grant and stored nothing: the app sends this again itself.
    if (response.status() === 428) { await route.fulfill({ response }); return; }
    sent.push({ key: request.headers()["idempotency-key"], body: boundary ? body.replaceAll(boundary, "boundary") : body });
    if (sent.length > 1) { await route.fulfill({ response }); return; }
    expect(response.status(), await response.text()).toBe(status);
    committed();
    await held;
    await route.abort("failed");
  });
  return { sent, firstCommitted, loseAnswer: release };
}

/** Save with a double click and an Enter while it is still sending, lose the answer, then Retry. */
async function saveLoseRetry(
  scope: Locator,
  save: Locator,
  { sent, firstCommitted, loseAnswer }: Awaited<ReturnType<typeof loseFirstAnswer>>,
  beforeRetry: () => Promise<void> = async () => {},
) {
  const page = scope.page();
  await save.dblclick();
  await firstCommitted;
  await page.keyboard.press("Enter");
  expect(sent).toHaveLength(1);
  loseAnswer();
  await expect(scope.getByRole("alert")).toHaveText(LOST);
  await expect(scope.getByRole("button", { name: "Retry", exact: true })).toHaveCount(1);
  expect(sent).toHaveLength(1);
  await beforeRetry();
  await scope.getByRole("button", { name: "Retry", exact: true }).click();
  await expect.poll(() => sent.length).toBe(2);
  expect(sent[0].key).toBeTruthy();
  expect(sent[0].body).not.toBe("");
  expect(sent[1]).toEqual(sent[0]);
}

async function list(request: APIRequestContext, user: FreshUser, path: string) {
  const response = await asUser(request, user).get(`/families/${user.familyId}/${path}`);
  expect(response.status(), await response.text()).toBe(200);
  return await response.json();
}

async function expectSignedIn(page: Page) {
  // An open dialog hides the header from the accessibility tree.
  await expect(page.getByRole("button", { name: "Quick add", exact: true, includeHidden: true })).toBeVisible();
}

test("confirming a food estimate again after a lost answer logs its foods once", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Fictional Food");
  await signIn(page, user);
  const lost = await loseFirstAnswer(page, `/families/${user.familyId}/food-entries/batch`, 201);
  await page.goto("/nutrition");
  await page.getByRole("button", { name: "Add food", exact: true }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("tab", { name: "Estimate" }).click();
  await dialog.getByLabel("Describe what you ate").fill("a banana and an apple");
  await dialog.getByRole("button", { name: "Estimate", exact: true }).click();
  await saveLoseRetry(dialog, dialog.getByRole("button", { name: "Save 2 items", exact: true }), lost);
  await expect(dialog).toBeHidden();
  expect(await list(request, user, `food-entries?member_id=${user.selfMemberId}`)).toHaveLength(2);
  await expectSignedIn(page);
});

test("saving a cycle day again after a lost answer keeps one entry", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Fictional Cycle");
  await signIn(page, user);
  const lost = await loseFirstAnswer(page, `/families/${user.familyId}/cycle-logs`, 201);
  await page.goto("/cycle");
  await page.getByRole("button", { name: "Log today", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("radiogroup", { name: "Flow" }).getByRole("radio", { name: "Medium", exact: true }).click();
  await saveLoseRetry(dialog, dialog.getByRole("button", { name: "Save entry", exact: true }), lost);
  await expect(dialog.getByRole("alert")).toBeHidden();
  const days = await list(request, user, `cycle-logs?member_id=${user.selfMemberId}`);
  expect(days).toHaveLength(1);
  expect(days[0]).toMatchObject({ flow: "medium" });
  await expectSignedIn(page);
});

test("saving a meal template again after a lost answer keeps one template", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Fictional Meal");
  await signIn(page, user);
  const lost = await loseFirstAnswer(page, `/families/${user.familyId}/meal-presets`, 201);
  await page.goto("/nutrition");
  await page.getByRole("button", { name: "Add food", exact: true }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("tab", { name: "Saved" }).click();
  await dialog.getByRole("button", { name: /meal/i }).last().click();
  await dialog.getByLabel("Meal name").fill("Fictional breakfast");
  await dialog.getByLabel(/^Calories/).fill("320");
  await saveLoseRetry(dialog, dialog.getByRole("button", { name: "Save meal", exact: true }), lost);
  await expect(dialog.getByRole("button", { name: "Save meal", exact: true })).toBeHidden();
  const presets = await list(request, user, "meal-presets");
  expect(presets.map((preset: { name: string }) => preset.name)).toEqual(["Fictional breakfast"]);
  await expectSignedIn(page);
});

test("uploading a study again after a lost answer keeps one collection", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Fictional Study");
  await signIn(page, user);
  const lost = await loseFirstAnswer(page, `/families/${user.familyId}/collections`, 201);
  await page.goto("/documents");
  await page.getByRole("button", { name: /^(Add|Upload)/ }).first().click();
  await page.getByRole("menuitem", { name: "Upload folder or scan series" }).click();
  const dialog = page.getByRole("dialog", { name: "Upload a scan or folder" });
  await dialog.getByLabel("…or files / a .zip").setInputFiles([1, 2].map((slice) => ({
    name: `slice-${slice}.txt`, mimeType: "text/plain", buffer: Buffer.from(`Fictional slice ${slice}`),
  })));
  await dialog.getByLabel("Study name").fill("Fictional MRI");
  await saveLoseRetry(dialog, dialog.getByRole("button", { name: "Upload 2 file(s)", exact: true }), lost);
  await expect(dialog).toBeHidden();
  const collections = await list(request, user, "collections");
  expect(collections).toHaveLength(1);
  expect(collections[0]).toMatchObject({ name: "Fictional MRI", document_count: 2 });
  await expectSignedIn(page);
});

/** An unprotected health-history link for the account's own person. */
async function mintIntakeLink(request: APIRequestContext, user: FreshUser): Promise<{ id: string; token: string }> {
  const api = asUser(request, user);
  const proof = await api.post("/auth/step-up", {
    data: { purpose: "sharing", family_id: user.familyId, ...await passwordProof(request, user, "current_password", { omit: true }) },
  });
  expect(proof.status(), await proof.text()).toBe(200);
  const link = await api.post(`/families/${user.familyId}/members/${user.selfMemberId}/intake-links`, {
    headers: { "X-Step-Up-Token": (await proof.json()).step_up_token },
    data: { password_protect: false },
  });
  expect(link.status(), await link.text()).toBe(201);
  return await link.json();
}

/** Open the public form with no account, skip every section and stop at its last step. */
async function fillIntake(page: Page, token: string) {
  await page.goto(`/intake#token=${token}`);
  const form = page.getByRole("region", { name: "Health history form" });
  await expect(form).toBeVisible();
  const submit = form.getByRole("button", { name: "Submit", exact: true });
  const skip = form.getByRole("button", { name: "Skip section", exact: true });
  while (await skip.isVisible()) await skip.click();
  await expect(submit).toBeVisible();
  return { form, submit };
}

// `page` below is a new anonymous browser context: nobody has signed in to it.
test("submitting a public intake form again after a lost answer queues one submission", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Fictional Intake");
  const { token } = await mintIntakeLink(request, user);
  const lost = await loseFirstAnswer(page, "/capabilities/intake/submit", 200);
  const { form, submit } = await fillIntake(page, token);
  await saveLoseRetry(form, submit, lost);
  await expect(page.getByText("Thank you", { exact: true })).toBeVisible();
  expect(await list(request, user, "intake-submissions")).toHaveLength(1);
});

test("an intake link revoked before Retry reads as unavailable and stores nothing more", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Fictional Revoked");
  const { id, token } = await mintIntakeLink(request, user);
  const lost = await loseFirstAnswer(page, "/capabilities/intake/submit", 200);
  const { form, submit } = await fillIntake(page, token);
  await saveLoseRetry(form, submit, lost, async () => {
    const revoked = await asUser(request, user).delete(`/families/${user.familyId}/intake-links/${id}`);
    expect(revoked.status()).toBe(204);
  });
  await expect(page.getByText("Link unavailable", { exact: true })).toBeVisible();
  expect(await list(request, user, "intake-submissions")).toHaveLength(1);
});
