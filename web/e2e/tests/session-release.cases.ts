/** Candidate-only journeys. These use integrated real issuers, never seeded sessions. */
import { randomBytes } from "node:crypto";
// @ts-expect-error Test-only Node crypto helper has no production declarations.
import { fixtureTotp } from "../fixture-totp.mjs";
import { test, expect, type Page } from "../session-playwright";
import { sessionCase, withCleanup, type SessionCase } from "./session-helpers";
import { demoEntranceBuilt } from "../session-matrix";

const passwordOverrides: Partial<Record<"user" | "admin", string>> = {};
const signCounts = { user: 0, admin: 0 };
function credential(realm: "user" | "admin", field: string) {
  if (field === "PASSWORD" && passwordOverrides[realm]) return passwordOverrides[realm]!;
  const value = process.env[`DM_SESSION_E2E_${realm.toUpperCase()}_${field}`];
  if (!value) throw new Error(`Release fixture requires fictional ${realm} ${field}`);
  return value;
}
async function installPasskey(c: SessionCase, page: Page) {
  const cdp = await c.context.newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  const { authenticatorId } = await cdp.send("WebAuthn.addVirtualAuthenticator", { options: {
    protocol: "ctap2", transport: "internal", hasResidentKey: true, hasUserVerification: true,
    isUserVerified: true, automaticPresenceSimulation: true,
  } });
  const enrolled = JSON.parse(credential(c.realm, "WEBAUTHN_CREDENTIAL"));
  enrolled.signCount = (enrolled.signCount ?? 0) + (++signCounts[c.realm]) * 10;
  await cdp.send("WebAuthn.addCredential", { authenticatorId, credential: enrolled });
  await page.evaluate(() => {
    const get = navigator.credentials.get.bind(navigator.credentials);
    navigator.credentials.get = options => {
      (window as unknown as { requestedUV: boolean }).requestedUV = options?.publicKey?.userVerification === "required";
      return get(options);
    };
  });
}
async function signIn(c: SessionCase, page: Page) {
  await c.control.advanceClock(31000);
  await page.goto(c.origin + "/login");
  await page.getByLabel("Email", { exact: true }).fill(credential(c.realm, "EMAIL"));
  await page.getByLabel("Password", { exact: true }).fill(credential(c.realm, "PASSWORD"));
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  if (c.realm === "admin") {
    await installPasskey(c, page);
    await page.getByRole("button", { name: /passkey|security key/i }).click();
    await expect.poll(() => page.evaluate(() => (window as unknown as { requestedUV?: boolean }).requestedUV)).toBe(true);
  } else {
    await page.getByLabel("Authentication code").fill(fixtureTotp(credential(c.realm, "TOTP_SECRET"), c.now()));
    await page.getByRole("button", { name: "Verify", exact: true }).click();
  }
  await expect(page.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
}
export function registerReleaseCases(realm: "user" | "admin") {
  test(`[release] ${realm}: real password and ${realm === "admin" ? "required WebAuthn UV" : "TOTP"} issuance, reload and logout`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "release" });
    await withCleanup(async () => {
      const page = await c.newPage(); await signIn(c, page);
      await c.assertPrivateCookies(); expect(await c.persistentCredentialCount()).toBe(0);
      await page.reload(); await expect(page.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
      await c.signOut(page); await page.reload();
      await expect(page.getByText("PHI-browser-sentinel", { exact: true })).toHaveCount(0);
    }, () => c.dispose());
  });
  test(`[release] ${realm}: final sign-in headers held across logout cannot resurrect identity`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "release" });
    await withCleanup(async () => {
      const page = await c.newPage();
      const path = c.prefix + (realm === "admin" ? "/factor/complete" : "/2fa/verify");
      const held = await c.control.holdNextHeaders(path);
      const signin = signIn(c, page); await held.waitCommitted();
      // The local recovery screen's real sign-out retires the captured reservation.
      const sibling = await c.newPage(); await sibling.goto(c.origin + "/");
      await c.signOut(sibling); await held.releaseHeaders();
      await signin.catch(() => {});
      await page.reload(); await expect(page.getByText("PHI-browser-sentinel", { exact: true })).toHaveCount(0);
      expect(await c.persistentCredentialCount()).toBe(0);
    }, () => c.dispose());
  });
  test(`[release] ${realm}: stale logout after a newer explicit sign-in has no cookie writes`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "release" });
    await withCleanup(async () => {
      const first = await c.newPage(); await signIn(c, first);
      const held = await c.control.holdNextRequest(c.prefix + "/logout");
      await c.signOut(first); await held.waitReceived();
      await c.control.advanceClock(31000);
      const newer = await c.newPage(); await signIn(c, newer);
      await held.dispatchRequest(); await held.waitCommitted();
      expect(await held.readOutcome()).toMatchObject({ status: 204, setCookieCount: 0 });
      await held.releaseHeaders(); await newer.reload();
      await expect(newer.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
    }, () => c.dispose());
  });
  test(`[release] ${realm}: captured finalization epoch fails after a later reservation`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "release" });
    await withCleanup(async () => {
      const first = await c.newPage();
      const held = await c.control.holdNextRequest(c.prefix + (realm === "admin" ? "/factor/complete" : "/2fa/verify"));
      const pending = signIn(c, first).catch(() => {}); await held.waitReceived();
      const newer = await c.newPage(); await signIn(c, newer);
      await held.dispatchRequest(); await held.waitCommitted();
      expect(await held.readOutcome()).toMatchObject({ status: 409, setCookieCount: 0 });
      await held.releaseHeaders(); await pending;
      await expect(newer.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
    }, () => c.dispose());
  });
  test(`[release] ${realm}: late credential change cannot undo logout and the changed credential signs in explicitly`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "release" });
    await withCleanup(async () => {
      const page = await c.newPage(); await signIn(c, page);
      const sibling = await c.newPage(); await sibling.goto(c.origin + "/");
      const next = "Fixture-" + randomBytes(16).toString("hex") + "!";
      if (realm === "user") {
        await page.goto(c.origin + "/security");
        await page.getByLabel("Current password", { exact: true }).first().fill(credential(realm, "PASSWORD"));
        await page.getByLabel("New password", { exact: true }).fill(next);
        await page.getByLabel("Confirm new password", { exact: true }).fill(next);
      } else {
        await page.goto(c.origin + "/admins");
        await page.getByText("you", { exact: true }).locator("xpath=ancestor::div[contains(@class,'p-4')][1]").getByRole("button").first().click();
        await page.getByLabel("New password (optional)", { exact: true }).fill(next);
      }
      const held = await c.control.holdNextHeaders(realm === "user" ? "/auth/opaque/change-password/finish" : "/admin/admins/:self");
      await page.getByRole("button", { name: realm === "user" ? "Change password" : "Save", exact: true }).click();
      // An operator change needs its own fresh passkey confirmation.
      if (realm === "admin") await page.getByRole("button", { name: "Use passkey", exact: true }).click();
      await held.waitCommitted(); expect((await held.readOutcome()).status).toBe(200);
      passwordOverrides[realm] = next;
      await c.signOut(sibling); await held.releaseHeaders();
      await expect(page.getByText("PHI-browser-sentinel", { exact: true })).toHaveCount(0);
      await signIn(c, page); await c.assertPrivateCookies();
      expect(await c.persistentCredentialCount()).toBe(0);
    }, () => c.dispose());
  });
  if (realm === "admin") {
    test("[release] operator: a fresh UV step-up authorizes exactly one privileged change; cancelling sends nothing", async ({ browser }) => {
      const c = await sessionCase(browser, { realm, profile: "release" });
      await withCleanup(async () => {
        const page = await c.newPage(); await signIn(c, page);
        page.on("dialog", dialog => void dialog.accept());
        await page.goto(c.origin + "/audit");
        // Cancel: the prompt closes and no prune request is ever sent.
        const prunes: string[] = [];
        page.on("request", req => { if (req.url().endsWith("/admin/audit-retention/prune")) prunes.push(req.method()); });
        await page.getByRole("button", { name: "Prune now", exact: true }).click();
        await page.getByRole("button", { name: "Cancel", exact: true }).click();
        expect(prunes).toEqual([]);
        // Confirm: one new UV assertion, one receipt, one mutation.
        const saved = page.waitForResponse(reply => reply.url().endsWith("/admin/audit-retention") && reply.request().method() === "PUT");
        await page.getByRole("button", { name: "Save retention", exact: true }).click();
        await page.getByRole("button", { name: "Use passkey", exact: true }).click();
        expect((await saved).status()).toBe(200);
        await expect.poll(() => page.evaluate(() => (window as unknown as { requestedUV?: boolean }).requestedUV)).toBe(true);
        // The session is unchanged by the step-up.
        await page.reload(); await expect(page.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
        expect(await c.persistentCredentialCount()).toBe(0);
      }, () => c.dispose());
    });
  }
  if (realm === "user") {
    test("[release] patient: real registration keeps recovery in its initiating tab", async ({ browser }) => {
      const c = await sessionCase(browser, { realm, profile: "release" });
      await withCleanup(async () => {
        const page = await c.newPage(); await page.goto(c.origin + "/register");
        await page.getByLabel("Your name", { exact: true }).fill("PHI-browser-sentinel");
        await page.getByLabel("What should we call your space?").fill("Fictional browser fixture");
        await page.getByRole("combobox", { name: "Country" }).fill("United Kingdom");
        await page.getByRole("option", { name: /United Kingdom/ }).click();
        await page.getByLabel("Email", { exact: true }).fill(`browser-registration-${randomBytes(8).toString("hex")}@example.com`);
        await page.getByLabel("Password", { exact: true }).fill("Fixture-" + randomBytes(16).toString("hex") + "!");
        for (const checkbox of await page.getByRole("checkbox").all()) await checkbox.check();
        await page.getByRole("button", { name: "Create account", exact: true }).click();
        await expect(page.getByRole("checkbox", { name: "I’ve saved my recovery phrase somewhere safe." })).toBeVisible();
        expect(await c.persistentCredentialCount()).toBe(0);
        const sibling = await c.newPage(); await sibling.goto(c.origin + "/");
        await expect(sibling.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
        await expect(sibling.getByRole("button", { name: "Copy phrase" })).toHaveCount(0);
        await page.getByRole("checkbox", { name: "I’ve saved my recovery phrase somewhere safe." }).check();
        await page.getByRole("button", { name: "Continue to DossierMD" }).click();
        expect(await c.persistentCredentialCount()).toBe(0);
      }, () => c.dispose());
    });
    test("[release] patient: real passkey completion and enrolled TOTP publish one cookie session", async ({ browser }) => {
      const c = await sessionCase(browser, { realm, profile: "release" });
      await withCleanup(async () => {
        const page = await c.newPage(); await c.control.advanceClock(31000); await page.goto(c.origin + "/login");
        await installPasskey(c, page);
        await page.getByLabel("Email", { exact: true }).fill(credential(realm, "EMAIL"));
        await page.getByRole("button", { name: "Sign in with a passkey", exact: true }).click();
        await page.getByLabel("Authentication code").fill(fixtureTotp(credential(realm, "TOTP_SECRET"), c.now()));
        await page.getByRole("button", { name: "Verify", exact: true }).click();
        await expect(page.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
        await c.assertPrivateCookies(); expect(await c.persistentCredentialCount()).toBe(0);
      }, () => c.dispose());
    });
    if (demoEntranceBuilt()) test("[release] patient: independent demo visitors remain read-only when the other signs out", async ({ browser }) => {
      const first = await sessionCase(browser, { realm, profile: "release" });
      const second = await sessionCase(browser, { realm, profile: "release" });
      await withCleanup(async () => {
        for (const c of [first, second]) {
          const page = await c.newPage(); await page.goto(c.origin + "/demo");
          const response = page.waitForResponse(reply => reply.url().endsWith("/auth/demo-session") && reply.request().method() === "POST");
          await page.getByRole("button", { name: "Open the demo" }).click();
          const issued = await response;
          expect(issued.status()).toBe(200);
          expect(Object.hasOwn(await issued.json(), "refresh_token")).toBe(false);
          await expect(page.getByText(/You[’']re exploring a live demo/)).toBeVisible();
          await c.assertPrivateCookies();
        }
        // Capture a real authenticated read internally; return no bearer or DTO to a reporter.
        const me = second.pages[0].waitForRequest(req => req.url().endsWith("/me") && !!req.headers().authorization);
        await second.pages[0].reload(); const read = await me;
        expect(await second.refusalStatus("/units", { method: "POST", headers: { Authorization: read.headers().authorization }, data: { name: "fictional denied write" } })).toBe(403);
        // The demo banner offers the canonical Exit, which calls the real provider logout.
        await first.pages[0].getByRole("button", { name: "Exit demo", exact: true }).click();
        await second.pages[0].reload(); await expect(second.pages[0].getByText(/You[’']re exploring a live demo/)).toBeVisible();
        expect(await second.persistentCredentialCount()).toBe(0);
      }, () => first.dispose(), () => second.dispose());
    });
  }
  if (realm === "user" && demoEntranceBuilt()) test("[release] patient: both demo entrances protect a live record and explicit demo stays read-only", async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "release" });
    await withCleanup(async () => {
      const page = await c.newPage(); await signIn(c, page);
      const before = await c.control.readSafeState();
      await page.goto(c.origin + "/login");
      await expect(page.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
      await expect(page.getByText("You're signed in to your record. Open the demo in a separate browser profile.")).toHaveCount(0);
      await page.goto(c.origin + "/demo");
      await expect(page.getByText("You're signed in to your record. Open the demo in a separate browser profile.")).toBeVisible();
      await expect(page.getByRole("button", { name: "Open the demo" })).toHaveCount(0);
      expect((await c.control.readSafeState()).demoIssueCount).toBe(before.demoIssueCount);
      await page.getByRole("link", { name: "Return to my record" }).click(); await c.signOut(page);
      await page.goto(c.origin + "/demo"); await page.getByRole("button", { name: "Open the demo" }).click();
      await expect(page.getByText(/You[’']re exploring a live demo/)).toBeVisible();
      expect(await c.persistentCredentialCount()).toBe(0);
    }, () => c.dispose());
  });
}
