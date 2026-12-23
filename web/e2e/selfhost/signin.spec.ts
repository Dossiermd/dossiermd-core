import { expect, test, type APIRequestContext } from "@playwright/test";

// The mail catcher the test stack sends through (selfhost/compose.test.yml).
const MAILPIT = process.env.E2E_MAILPIT_URL ?? "http://127.0.0.1:8025";

async function mailedCode(request: APIRequestContext, to: string): Promise<string> {
  let code: string | undefined;
  await expect(async () => {
    const list = await request.get(`${MAILPIT}/api/v1/search?query=${encodeURIComponent(`to:${to}`)}`);
    expect(list.status()).toBe(200);
    const [message] = (await list.json()).messages as { ID: string }[];
    expect(message, `no mail to ${to} yet`).toBeDefined();
    const body = await request.get(`${MAILPIT}/api/v1/message/${message.ID}`);
    code = /\b(\d{6})\b/.exec((await body.json()).Text)?.[1];
    expect(code, "a 6-digit code in the mail").toBeDefined();
  }).toPass({ timeout: 30_000 });
  return code!;
}

/**
 * A person signs up on a fresh production install, proves their address with the mailed code,
 * then signs in from a fresh browser: every hop the browser takes goes through the edge, and the
 * production start-up checks have passed for the API to be up at all.
 */
test("a new account signs up, verifies its email and signs in on the production stack", async ({ page, request }) => {
  const stamp = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  const email = `selfhost-${stamp}@example.com`;
  const password = `Selfhost-${stamp}-Horse!9`;

  await page.goto("/register");
  await page.getByLabel("Your name").fill("Sam Selfhost");
  await page.getByLabel("What should we call your space?").fill("Selfhost family");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  // The consent boxes render once the account terms load: wait for them, never snapshot an empty list.
  const consent = page.getByRole("group", { name: "Before creating your account" }).getByRole("checkbox");
  await expect(consent).toHaveCount(3);
  for (const box of await consent.all()) await box.check();
  await page.getByRole("button", { name: "Create account" }).click();

  const serverKeys = page.getByRole("dialog", { name: "Verify server security keys" });
  const codeBox = page.getByRole("textbox", { name: "6-digit code" });
  await expect(serverKeys.or(codeBox).first()).toBeVisible();
  if (await serverKeys.isVisible()) await serverKeys.getByRole("button", { name: "Trust this server" }).click();
  await codeBox.fill(await mailedCode(request, email));
  await page.getByRole("button", { name: "Continue" }).click();

  // The account exists once its recovery phrase is shown. Start again from a cleared browser
  // and sign in.
  await expect(page.getByRole("heading", { name: "One last thing" })).toBeVisible();
  await page.context().clearCookies();
  await page.goto("/login");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  const disclaimer = page.getByRole("dialog", { name: "Before you start" });
  await expect(serverKeys.or(disclaimer).first()).toBeVisible();
  if (await serverKeys.isVisible()) await serverKeys.getByRole("button", { name: "Trust this server" }).click();
  await disclaimer.getByRole("checkbox", { name: /does not provide medical advice/ }).check();
  await disclaimer.getByRole("button", { name: "I understand — continue" }).click();
  await expect(page.getByRole("heading", { name: "Welcome to DossierMD", exact: true })).toBeVisible();
});
