import { registerBrowserCoordinationCases } from "./session-coordination.cases";
import { registerSessionBoundaryCases } from "./session-boundary.cases";
import { sessionCase, withCleanup } from "./session-helpers";
import { registerReleaseCases } from "./session-release.cases";
import { demoEntranceBuilt } from "../session-matrix";
registerBrowserCoordinationCases(sessionCase);
registerSessionBoundaryCases("user");
if (process.env.DM_SESSION_E2E_PROFILE === "release") registerReleaseCases("user");

import { test, expect } from "../session-playwright";
for (const candidateTabs of [[0], [1]]) {
  test(`[adapter] patient: one legacy copy in tab ${candidateTabs[0]} adopts without a second reservation`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm: "user", profile: "adapter" });
    const gate = await c.holdMutationLock();
    await withCleanup(async () => {
      await c.openLegacyTabs(2, candidateTabs); await gate.release();
      for (const page of c.pages) await expect(page.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
      expect(await c.control.readSafeState()).toMatchObject({ migrationReservationCount: 1, legacyExchangeCount: 1, liveSessionCount: 1, revokedSessionCount: 0, reuseNoticeCount: 0 });
      expect(await c.draftCopies()).toBe(4); expect(await c.persistentCredentialCount()).toBe(0);
      await Promise.all(c.pages.map(page => page.reload()));
      for (const page of c.pages) await expect(page.getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
      expect((await c.control.readSafeState()).migrationReservationCount).toBe(1); expect(await c.draftCopies()).toBe(4);
    }, () => gate.release(), () => c.dispose());
  });
}
test("[adapter] patient: first-cookie crash without a memory candidate requires explicit sign-in", async ({ browser }) => {
  const c = await sessionCase(browser, { realm: "user", profile: "adapter" }); const gate = await c.holdMutationLock();
  await withCleanup(async () => {
    const held = await c.control.holdNextHeaders("/auth/legacy-exchange");
    await c.openLegacyTabs(1); await gate.release(); await held.waitCommitted();
    const outcome = await held.readOutcome();
    expect(outcome.status, "Crash fixture must commit a successful exchange before discarding its first cookie").toBe(200);
    expect(outcome.setCookieCount).toBeGreaterThan(0);
    await c.pages[0].close(); await held.discardResponse();
    expect((await c.context.cookies(c.origin)).some(cookie => cookie.name.endsWith("-refresh")), "No first refresh cookie may arrive after the crashed exchange").toBe(false);
    const replacement = await c.newPage(); await replacement.goto(c.origin + "/");
    await c.expectSessionMessage(replacement, "Sign in again when you're connected. Your saved records are safe.");
    expect((await c.control.readSafeState()).migrationReservationCount).toBe(1);
    expect(await c.persistentCredentialCount()).toBe(0);
  }, () => gate.release(), () => c.dispose());
});

test("[adapter] patient: unanswered legacy exchange retries its saved operation while memory survives", async ({ browser }) => {
  const c = await sessionCase(browser, { realm: "user", profile: "adapter" }); const gate = await c.holdMutationLock();
  await withCleanup(async () => {
    await c.control.failNextRequest("/auth/legacy-exchange"); await c.openLegacyTabs(1); await gate.release();
    await c.expectSessionMessage(c.pages[0], "Sign in again when you're connected. Your saved records are safe.");
    expect((await c.control.readSafeState()).migrationReservationCount).toBe(1);
    expect(await c.persistentCredentialCount()).toBe(0);
    await c.pages[0].evaluate(() => window.dispatchEvent(new Event("online")));
    await expect(c.pages[0].getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
    expect(await c.control.readSafeState()).toMatchObject({ migrationReservationCount: 1, legacyExchangeCount: 1, distinctExchangeOperationCount: 1, reuseNoticeCount: 0 });
    expect(await c.draftCopies()).toBe(2);
  }, () => gate.release(), () => c.dispose());
});
test("[adapter] patient: old-bundle access and native browser refresh refuse before one no-cache migration", async ({ browser }) => {
  const c = await sessionCase(browser, { realm: "user", profile: "adapter" }); const gate = await c.holdMutationLock();
  await withCleanup(async () => {
    await c.assertOldBundleRefused(); await c.openLegacyTabs(1); await gate.release();
    await expect(c.pages[0].getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
    await c.pages[0].reload();
    await expect(c.pages[0].getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
    expect(await c.control.readSafeState()).toMatchObject({ migrationReservationCount: 1, legacyExchangeCount: 1, liveSessionCount: 1 });
    expect(await c.persistentCredentialCount()).toBe(0);
  }, () => gate.release(), () => c.dispose());
});

test("[adapter] patient: delayed SSE ticket never opens a stream after logout", async ({ browser }) => {
  const c = await sessionCase(browser, { realm: "user", profile: "adapter" });
  await withCleanup(async () => {
    await c.seedCommittedCookieSession(); const held = await c.control.holdNextHeaders("/events/ticket");
    await c.openTabs(1); await held.waitCommitted(); await c.signOut(c.pages[0]);
    const before = await c.control.readSafeState(); await held.releaseHeaders();
    await expect(c.pages[0].getByText("PHI-browser-sentinel")).toHaveCount(0);
    expect((await c.control.readSafeState()).sseOpenCount).toBe(before.sseOpenCount);
  }, () => c.dispose());
});

if (demoEntranceBuilt()) test("[adapter] patient: a cookie arriving while demo intent waits under the lock preserves the record", async ({ browser }) => {
  const c = await sessionCase(browser, { realm: "user", profile: "adapter" });
  let gate: Awaited<ReturnType<typeof c.holdMutationLock>> | undefined;
  await withCleanup(async () => {
    const page = await c.newPage(); await page.goto(c.origin + "/demo");
    await expect(page.getByRole("button", { name: "Open the demo" })).toBeVisible();
    gate = await c.holdMutationLock(); await page.getByRole("button", { name: "Open the demo" }).click();
    // Adapter setup commits the real core session and changes the jar without a tab publication.
    await c.seedCommittedCookieSession(); await gate.release();
    await expect(page.getByText("You're signed in to your record. Open the demo in a separate browser profile.")).toBeVisible();
    expect((await c.control.readSafeState()).demoIssueCount).toBe(0);
    expect((await c.control.readSafeState()).liveSessionCount).toBe(1);
  }, () => gate?.release(), () => c.dispose());
});
if (demoEntranceBuilt()) test("[adapter] patient: both demo entrances preserve an unverified cookie identity", async ({ browser }) => {
  const c = await sessionCase(browser, { realm: "user", profile: "adapter" });
  await withCleanup(async () => {
    await c.seedCommittedCookieSession(); await c.control.enableDemoEntrance();
    for (const path of ["/demo", "/login"]) {
      await c.control.failNextRequest("/auth/refresh");
      const page = await c.newPage(); await page.goto(c.origin + path);
      await c.expectSessionMessage(page, "You're signed in to your record. Open the demo in a separate browser profile.");
      await expect(page.getByRole("button", { name: "Open the demo" })).toHaveCount(0);
      await page.close();
    }
    expect((await c.control.readSafeState()).demoIssueCount).toBe(0);
    expect((await c.control.readSafeState()).liveSessionCount).toBe(1);
  }, () => c.dispose());
});
