import { registerBrowserCoordinationCases } from "./session-coordination.cases";
import { registerSessionBoundaryCases } from "./session-boundary.cases";
import { sessionCase, withCleanup } from "./session-helpers";
import { registerReleaseCases } from "./session-release.cases";
import { demoEntranceBuilt } from "../session-matrix";
registerBrowserCoordinationCases(sessionCase);
registerSessionBoundaryCases("user");
if (process.env.DM_SESSION_E2E_PROFILE === "release") registerReleaseCases("user");

import { test, expect } from "../session-playwright";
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
