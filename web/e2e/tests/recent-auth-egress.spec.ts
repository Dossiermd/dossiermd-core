import { createHash, createHmac } from "node:crypto";
import { readFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { expect, test, type Page, type APIRequestContext, type Locator } from "@playwright/test";
import { asUser, passwordProof, registerFreshUser, signIn, type FreshUser } from "./helpers";

// Proof responses and headers must never enter retained browser diagnostics.
test.use({ trace: "off", screenshot: "off", video: "off" });
const title = "Confirm it's you";
const failed = "Could not confirm it's you. Try again.";
const prompt = (page: Page) => page.getByRole("dialog", { name: title });
async function archiveChoice(page: Page) {
  await page.goto("/your-data");
  const acknowledgment = page.getByRole("checkbox", { name: /This archive is not encrypted/ });
  await acknowledgment.check();
  return acknowledgment;
}
async function confirm(page: Page, password: string, factor?: string) {
  await prompt(page).getByLabel("Current password", { exact: true }).fill(password);
  if (factor) await prompt(page).getByLabel("Authenticator or recovery code").fill(factor);
  await prompt(page).getByRole("button", { name: "Confirm", exact: true }).click();
}
function totp(secret: string) {
  const bits = [...secret.toUpperCase()].map(c => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(c).toString(2).padStart(5, "0")).join("");
  const key = Buffer.from(bits.match(/.{8}/g)!.map(byte => parseInt(byte, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30_000)));
  const digest = createHmac("sha1", key).update(counter).digest();
  return ((digest.readUInt32BE(digest[19] & 15) & 0x7fffffff) % 1_000_000).toString().padStart(6, "0");
}
async function factor(request: APIRequestContext, user: FreshUser) {
  const setup = await asUser(request, user).post(`/auth/2fa/setup`, { data: await passwordProof(request, user, "current_password") });
  expect(setup.status()).toBe(200);
  const secret: string = (await setup.json()).secret;
  const enabled = await asUser(request, user).post(`/auth/2fa/enable`, { data: { code: totp(secret), ...await passwordProof(request, user, "current_password") } });
  expect(enabled.status()).toBe(200);
  return secret;
}
function expireProof(receipt: string) {
  const url = process.env.DM_TEST_REDIS_URL;
  if (!url || process.env.E2E_RECENT_AUTH_STORE_CONTROL !== "1") throw new Error("Use the isolated scratch Redis DB15 and E2E_RECENT_AUTH_STORE_CONTROL=1 for this acceptance test.");
  const parsed = new URL(url);
  if (!["127.0.0.1", "localhost"].includes(parsed.hostname) || parsed.pathname !== "/15") throw new Error("Receipt expiry control requires loopback scratch Redis DB15.");
  // Only the hash crosses stdin; neither the raw receipt nor store URL enters argv/output.
  const result = spawnSync(process.env.E2E_PYTHON ?? "python", ["-c", "import sys,json,redis; p=json.load(sys.stdin); n=redis.Redis.from_url(p['url']).delete(p['key']); sys.exit(0 if n==1 else 1)"], {
    input: JSON.stringify({ url, key: `recent-auth:v1:receipt:${createHash("sha256").update(receipt).digest("hex")}` }), stdio: ["pipe", "ignore", "ignore"],
  });
  expect(result.status, "exact scratch receipt was removed").toBe(0);
}
async function contained(control: Locator, dialog: Locator) {
  await control.scrollIntoViewIfNeeded();
  const box = await control.boundingBox(), viewport = await dialog.boundingBox();
  expect(box && viewport).toBeTruthy();
  expect(box!.x).toBeGreaterThanOrEqual(viewport!.x);
  expect(box!.y).toBeGreaterThanOrEqual(viewport!.y);
  expect(box!.x + box!.width).toBeLessThanOrEqual(viewport!.x + viewport!.width + 1);
  expect(box!.y + box!.height).toBeLessThanOrEqual(viewport!.y + viewport!.height + 1);
}

test("recent_auth_dialog_focus_and_announcements", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  await signIn(page, user);
  const choice = await archiveChoice(page);
  let artifacts = 0;
  page.on("request", sent => { if (sent.method() === "GET" && new URL(sent.url()).pathname.endsWith("/archive")) artifacts++; });
  const trigger = page.getByRole("button", { name: "Download my archive" });
  await trigger.click();
  await expect(prompt(page)).toHaveAccessibleDescription("Enter your password or use a passkey to download your data.");
  await expect(prompt(page).getByLabel("Current password", { exact: true })).toBeFocused();
  for (let i = 0; i < 8; i++) {
    await page.keyboard.press("Tab");
    expect(await prompt(page).evaluate(el => el.contains(document.activeElement))).toBe(true);
  }
  await confirm(page, "incorrect synthetic password");
  await expect(prompt(page).locator('[aria-live="polite"]')).toHaveText(failed);
  await prompt(page).getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(prompt(page)).toBeHidden();
  await expect(trigger).toBeFocused();
  await expect(choice).toBeChecked();
  await expect(page.getByText("Download cancelled.", { exact: true })).toBeVisible();
  expect(artifacts).toBe(0);
  const receipts: string[] = [];
  page.on("response", async response => {
    if (new URL(response.url()).pathname === "/auth/step-up" && response.status() === 200) receipts.push((await response.json()).step_up_token);
  });
  await trigger.click();
  const downloaded = page.waitForEvent("download");
  await confirm(page, user.password);
  const file = await downloaded;
  expect(await file.failure()).toBeNull();
  expect(artifacts).toBe(1);
  const bytes = readFileSync((await file.path())!);
  const storage = await page.evaluate(() => JSON.stringify({ local: { ...localStorage }, session: { ...sessionStorage }, url: location.href }));
  expect(receipts.length).toBe(1);
  expect(receipts.some(value => storage.includes(value) || bytes.includes(Buffer.from(value)))).toBe(false);
});

for (const mode of ["light", "dark"] as const) test(`recent_auth_actions_reflow_at_200_percent_${mode}`, async ({ page, request }) => {
  const user = await registerFreshUser(request);
  await signIn(page, user);
  const secret = await factor(request, user);
  await page.reload();
  await page.emulateMedia({ colorScheme: mode });
  await page.setViewportSize({ width: 320, height: 640 });
  await archiveChoice(page);
  await page.evaluate(mode => { document.documentElement.style.fontSize = "200%"; document.documentElement.classList.toggle("dark", mode === "dark"); }, mode);
  await page.getByRole("button", { name: "Download my archive" }).click();
  await expect(prompt(page).getByLabel("Authenticator or recovery code")).toBeVisible();
  await confirm(page, "incorrect synthetic password", totp(secret));
  await expect(prompt(page).locator('[aria-live="polite"]')).toHaveText(failed);
  for (const name of ["Show password", "Confirm", "Use a passkey", "Cancel", "Close"]) await contained(prompt(page).getByRole("button", { name, exact: true }), prompt(page));
  await prompt(page).getByRole("button", { name: "Cancel", exact: true }).click();
});

test("CSV preserves selected person metric and source through proof", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  const created = await asUser(request, user).post(`/families/${user.familyId}/measurements`, { data: { member_id: user.selfMemberId, metric_type: "weight", value: 72, unit: "kg", source: "manual", measured_at: new Date().toISOString() } });
  expect(created.status()).toBe(201);
  await signIn(page, user);
  await page.goto(`/measurements/table?member=${user.selfMemberId}&metric=weight`);
  await page.getByLabel("Filter by source").selectOption("manual");
  await page.getByRole("button", { name: "Export these", exact: true }).click();
  const sent = page.waitForRequest(r => new URL(r.url()).pathname.endsWith("/measurements/export.csv"));
  const downloaded = page.waitForEvent("download");
  await confirm(page, user.password);
  const query = new URL((await sent).url()).searchParams;
  expect(query.get("member_id")).toBe(user.selfMemberId);
  expect(query.get("metric_type")).toBe("weight");
  expect(query.get("source")).toBe("manual");
  expect(await (await downloaded).failure()).toBeNull();
});

test("background expiry gives one reproof and one successful retry", async ({ page, request }) => {
  const user = await registerFreshUser(request);
  await signIn(page, user);
  await page.goto("/your-data");
  await page.getByText("Taking too long? Prepare it in the background", { exact: true }).click();
  await page.getByRole("button", { name: "Prepare archive", exact: true }).click();
  const proof = page.waitForResponse(r => new URL(r.url()).pathname === "/auth/step-up" && r.status() === 200);
  await confirm(page, user.password);
  const receipt = (await (await proof).json()).step_up_token;
  const ready = page.getByRole("button", { name: "Download", exact: true });
  await expect(ready).toBeVisible({ timeout: 60_000 });
  expireProof(receipt);
  let attempts = 0;
  page.on("request", sent => { if (new URL(sent.url()).pathname.endsWith("/download")) attempts++; });
  await ready.click();
  await expect(prompt(page).locator('[aria-live="polite"]')).toHaveText("Confirm it's you before downloading your data.");
  const downloaded = page.waitForEvent("download");
  await confirm(page, user.password);
  expect(await (await downloaded).failure()).toBeNull();
  expect(attempts).toBe(2);
});

test("registered passkey requires UV and cancellation never downloads", async ({ page, request, context }) => {
  const user = await registerFreshUser(request);
  await signIn(page, user);
  const cdp = await context.newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  const { authenticatorId } = await cdp.send("WebAuthn.addVirtualAuthenticator", { options: { protocol: "ctap2", transport: "internal", hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
  await page.goto("/security");
  await page.getByRole("button", { name: "Add a passkey", exact: true }).click();
  await page.locator("#passkey-add-password").fill(user.password);
  const registered = page.waitForResponse(r => new URL(r.url()).pathname.endsWith("/passkeys/register/complete"));
  await page.getByRole("button", { name: "Confirm & add passkey", exact: true }).click();
  expect((await registered).ok()).toBe(true);
  await archiveChoice(page);
  await page.getByRole("button", { name: "Download my archive" }).click();
  const downloaded = page.waitForEvent("download");
  await prompt(page).getByRole("button", { name: "Use a passkey" }).click();
  expect(await (await downloaded).failure()).toBeNull();
  // Reload discards the memory-only grant; the enrolled credential remains real.
  await archiveChoice(page);
  await cdp.send("WebAuthn.setResponseOverrideBits", { authenticatorId, isUserVerified: false });
  let artifacts = 0;
  page.on("request", sent => { if (new URL(sent.url()).pathname.endsWith("/archive")) artifacts++; });
  await page.getByRole("button", { name: "Download my archive" }).click();
  await prompt(page).getByRole("button", { name: "Use a passkey" }).click();
  await expect(prompt(page).locator('[aria-live="polite"]')).not.toBeEmpty();
  await prompt(page).getByRole("button", { name: "Cancel", exact: true }).click();
  expect(artifacts).toBe(0);
  await cdp.send("WebAuthn.setResponseOverrideBits", { authenticatorId, isUserVerified: true });
  await cdp.send("WebAuthn.setAutomaticPresenceSimulation", { authenticatorId, enabled: false });
  await page.getByRole("button", { name: "Download my archive" }).click();
  const begin = page.waitForResponse(r => new URL(r.url()).pathname === "/auth/step-up/passkey/begin");
  await prompt(page).getByRole("button", { name: "Use a passkey" }).click();
  expect((await begin).ok()).toBe(true);
  await prompt(page).getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(prompt(page)).toBeHidden();
  expect(artifacts).toBe(0);
  await cdp.send("WebAuthn.removeVirtualAuthenticator", { authenticatorId });
});

test("old clients receive typed 428 before any attachment", async ({ request }) => {
  const user = await registerFreshUser(request);
  for (const suffix of ["export?fmt=json", "export?fmt=fhir", "archive", "backup", "measurements/export.csv"]) {
    const response = await asUser(request, user).get(`/families/${user.familyId}/${suffix}`);
    expect(response.status()).toBe(428);
    expect((await response.json()).detail.code).toBe("recent_auth_required");
    expect(response.headers()["content-disposition"]).toBeUndefined();
  }
});

test("account replacement cancels pending proof without an artifact", async ({ page, request, context }) => {
  const user = await registerFreshUser(request), replacement = await registerFreshUser(request);
  await signIn(page, user);
  await archiveChoice(page);
  let artifacts = 0;
  page.on("request", sent => { if (new URL(sent.url()).pathname.endsWith("/archive")) artifacts++; });
  await page.getByRole("button", { name: "Download my archive" }).click();
  const other = await context.newPage();
  await other.goto("/your-data");
  await other.getByRole("button", { name: /person.*account|account.*menu/i }).click();
  await other.getByRole("menuitem", { name: "Sign out", exact: true }).click();
  await signIn(other, replacement);
  await expect(prompt(page)).toBeHidden();
  expect(artifacts).toBe(0);
  await other.close();
});
