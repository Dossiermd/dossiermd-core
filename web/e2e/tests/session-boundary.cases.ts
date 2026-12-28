import { test, expect } from "../session-playwright";
import { sessionCase, withCleanup } from "./session-helpers";

export function registerSessionBoundaryCases(realm: "user" | "admin") {
  const prefix = realm === "user" ? "/auth" : "/admin/auth";
  test(`[adapter] ${realm}: real Secure HttpOnly Strict cookies and no persistent credentials`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => { await c.openTabs(2); await c.assertPrivateCookies(); expect(await c.persistentCredentialCount()).toBe(0); }, () => c.dispose());
  });
  test(`[adapter] ${realm}: leader death after commit recovers the durable ID beyond 30 seconds`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(2); const before = await c.control.readSafeState();
      // Park the survivor before the crash: a focus wake must not recover the pending
      // operation and then make the explicit reload perform an unrelated rotation.
      await c.pages[1].goto(c.origin + "/__session_fixture");
      const held = await c.control.holdNextHeaders(prefix + "/refresh");
      await c.expireAccessAndRead(c.pages[0]); await held.waitCommitted();
      expect((await held.readOutcome()).status, "Leader must die after a successful refresh commit").toBe(200);
      await c.pages[0].close(); await c.control.advanceClock(31000);
      await held.discardResponse(); await c.pages[1].goto(c.origin + "/");
      await expect(c.pages[1].getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
      const after = await c.control.readSafeState();
      expect(after.rotationCount - before.rotationCount, "The parked survivor must recover one committed operation after 31 seconds").toBe(1);
      expect(after.reuseNoticeCount).toBe(0); expect(await c.persistentCredentialCount()).toBe(0);
    }, () => c.dispose());
  });
  test(`[adapter] ${realm}: delivered Set-Cookie with lost body acknowledges the same successor`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(1); const before = await c.control.readSafeState();
      const held = await c.control.holdNextHeaders(prefix + "/refresh");
      await c.expireAccessAndRead(c.pages[0]); await held.waitCommitted(); await held.releaseHeaders(true);
      // Wait for the real failed body read to release the mutation lock before reload.
      await expect.poll(() => c.pages[0].evaluate(name => navigator.locks.query().then(state => !state.held?.some(lock => lock.name === name)), realm === "user" ? "dossiermd-auth-mutation" : "dossiermd-admin-auth-mutation")).toBe(true);
      await c.pages[0].reload();
      await expect(c.pages[0].getByText("PHI-browser-sentinel", { exact: true }).first()).toBeVisible();
      // The page's own 401 recovery and the reload's boot refresh race to be the next refresh, so
      // assert the protocol rather than a count: whichever comes next replays the held operation
      // (an acknowledgement, no rotation), and only a new operation ID may rotate.
      const after = await c.control.readSafeState();
      const operations = after.refreshOperations.slice(before.refreshOperations.length);
      expect(operations.length, "The held refresh and its acknowledgement must both reach the API").toBeGreaterThanOrEqual(2);
      expect(operations[1], "The refresh after a lost body must replay the committed operation").toBe(operations[0]);
      expect(after.rotationCount - before.rotationCount, "Only a new operation ID may rotate").toBe(new Set(operations).size);
    }, () => c.dispose());
  });
  test(`[adapter] ${realm}: logout masks PHI before delayed refresh headers arrive`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(2); const held = await c.control.holdNextHeaders(prefix + "/refresh");
      await c.expireAccessAndRead(c.pages[0]); await held.waitCommitted();
      await c.signOut(c.pages[1]);
      for (const page of c.pages) await expect(page.getByText("PHI-browser-sentinel")).toHaveCount(0);
      await held.releaseHeaders();
      await expect.poll(async () => (await c.control.readSafeState()).oldSessionRevoked).toBe(true);
      await c.pages[0].reload(); await expect(c.pages[0].getByText("PHI-browser-sentinel")).toHaveCount(0);
      expect(await c.persistentCredentialCount()).toBe(0);
    }, () => c.dispose());
  });
  test(`[adapter] ${realm}: delayed me cannot publish after a sibling boundary`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(2); const held = await c.control.holdNextHeaders(realm === "user" ? "/me" : "/admin/auth/me");
      const reload = c.pages[0].reload(); await held.waitCommitted();
      await c.signOut(c.pages[1]); await held.releaseHeaders(); await reload;
      await expect(c.pages[0].getByText("PHI-browser-sentinel")).toHaveCount(0);
    }, () => c.dispose());
  });
  test(`[adapter] ${realm}: offline logout retries before any silent bootstrap`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(2); await c.context.setOffline(true);
      // The bound is on DossierMD's work (the offline logout drain), measured in the page from the
      // Sign out activation to the signed-out state. Playwright's own wait for a busy, still-loading
      // dashboard to hold still before it clicks is not part of it.
      await c.pages[0].evaluate(() => {
        const w = window as unknown as { signOutActivatedAt?: number };
        document.addEventListener("click", (e) => {
          const hit = (e.target as Element | null)?.closest('[role="menuitem"],button');
          if (w.signOutActivatedAt === undefined && hit?.textContent?.trim() === "Sign out") w.signOutActivatedAt = performance.now();
        }, { capture: true });
      });
      await c.signOut(c.pages[0]);
      const signOutMs = await c.pages[0].evaluate(() => performance.now() - ((window as unknown as { signOutActivatedAt?: number }).signOutActivatedAt ?? NaN));
      expect(signOutMs).toBeLessThan(4000);
      await expect(c.pages[0].getByText("Signed out on this browser. We couldn't reach DossierMD to end the server session. We'll retry when you're connected.")).toBeVisible();
      const before = await c.control.readSafeState(); await c.context.setOffline(false); await c.pages[0].reload();
      await expect.poll(async () => (await c.control.readSafeState()).logoutCount).toBeGreaterThan(before.logoutCount);
      expect((await c.control.readSafeState()).rotationCount).toBe(before.rotationCount);
      await expect(c.pages[0].getByText("PHI-browser-sentinel")).toHaveCount(0);
    }, () => c.dispose());
  });
  for (const missing of ["storage", "locks", "channel"] as const) {
    test(`[adapter] ${realm}: missing ${missing} fails before any rotation`, async ({ browser }) => {
      const c = await sessionCase(browser, { realm, profile: "adapter" });
      await withCleanup(async () => {
        await c.seedCommittedCookieSession();
        await c.context.addInitScript(which => {
          if (which === "storage") Object.defineProperty(window, "localStorage", { get() { throw new DOMException("Blocked", "SecurityError"); } });
          if (which === "locks") Object.defineProperty(navigator, "locks", { value: undefined });
          if (which === "channel") Object.defineProperty(window, "BroadcastChannel", { value: undefined });
        }, missing);
        const page = await c.newPage(); await page.goto(c.origin + "/login");
        await c.expectSessionMessage(page, "Update your browser or allow site storage to sign in securely.");
        await expect(page.getByText("PHI-browser-sentinel")).toHaveCount(0);
        expect((await c.control.readSafeState()).rotationCount).toBe(0);
      }, () => c.dispose());
    });
  }
  test(`[adapter] ${realm}: history Back after logout shows no PHI after restore or auth-channel eviction`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(2);
      const reasons: string[] = [];
      const cdp = await c.context.newCDPSession(c.pages[0]);
      await cdp.send("Page.enable");
      cdp.on("Page.backForwardCacheNotUsed", event => {
        // Only CDP reason enums; never include frame URLs or request/response data.
        reasons.push(...event.notRestoredExplanations.map(reason => reason.reason));
      });
      await c.pages[0].evaluate(() => window.addEventListener("pageshow", event => {
        (window as unknown as { bfcacheRestored: boolean }).bfcacheRestored = event.persisted;
      }));
      // Navigate away from a settled page: a dashboard still loading has fetches in flight, and a
      // response reaching the cached page evicts it ("IgnoreEventAndEvict") ahead of the channel.
      await c.settled(c.pages[0]);
      await c.pages[0].goto(c.origin + "/__session_fixture");
      const beforeLogout = await c.control.readSafeState(); await c.signOut(c.pages[1]);
      await expect.poll(async () => (await c.control.readSafeState()).logoutCount).toBe(beforeLogout.logoutCount + 1);
      const beforeBack = await c.control.readSafeState();
      expect(beforeBack.liveSessionCount).toBe(0);
      await c.pages[0].goBack({ waitUntil: "commit" });
      // Chromium evicts a cached auth-channel recipient on logout.
      // Accept only that proven eviction or a real persisted pageshow, never a generic reload.
      try {
        await expect.poll(async () => {
          const restored = await c.pages[0].evaluate(() => (window as unknown as { bfcacheRestored?: boolean }).bfcacheRestored === true);
          return restored || (reasons.length > 0 && reasons.every(reason => reason === "BroadcastChannelOnMessage"));
        }).toBe(true);
      } catch {
        throw new Error(`History return requires persisted restore or auth-channel eviction; CDP reasons=${JSON.stringify(reasons)}; ${await c.safeDiagnostics(c.pages[0])}`);
      }
      const restored = await c.pages[0].evaluate(() => (window as unknown as { bfcacheRestored?: boolean }).bfcacheRestored === true);
      console.info(`${realm}: history persisted=${restored}; CDP reasons=${JSON.stringify(reasons)}`);
      await expect(c.pages[0].getByLabel("Email", { exact: true })).toBeVisible();
      await expect(c.pages[0].getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
      await expect(c.pages[0].getByText("PHI-browser-sentinel")).toHaveCount(0);
      await expect(c.pages[0].getByText("PHI-record-sentinel")).toHaveCount(0);
      const afterBack = await c.control.readSafeState();
      const readDiagnostics = JSON.stringify({ before: beforeBack.resourceReadsByRoute, after: afterBack.resourceReadsByRoute,
        instanceInfoReads: afterBack.instanceInfoReadCount - beforeBack.instanceInfoReadCount });
      expect(afterBack, `History return read routes: ${readDiagnostics}`).toMatchObject({ liveSessionCount: 0,
        rotationCount: beforeBack.rotationCount, resourceReadCount: beforeBack.resourceReadCount });
      expect(await c.persistentCredentialCount()).toBe(0);
    }, () => c.dispose());
  });
  test(`[adapter] ${realm}: origin and native-mode browser refusals precede credential use`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(1); const before = await c.control.readSafeState();
      for (const origin of [undefined, "null", "https://attacker.test", "https://app.us.dossiermd.test", "https://app.eu.dossiermd.test.evil:7441"]) {
        const status = await c.refusalStatus(prefix + "/refresh", { method: "POST",
          headers: { ...(origin ? { Origin: origin } : {}), "X-Session-Transport": "browser", "X-DossierMD-CSRF": "1" },
          data: { request_id: "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" },
        });
        expect(status).toBe(400);
      }
      expect(await c.refusalStatus(prefix + "/refresh", { method: "POST", headers: { Origin: c.origin }, data: { refresh_token: "synthetic-invalid" } })).toBe(426);
      expect(await c.refusalStatus(realm === "user" ? "/me" : "/admin/auth/me")).toBe(401);
      expect((await c.control.readSafeState()).rotationCount).toBe(before.rotationCount);
    }, () => c.dispose());
  });
  test(`[adapter] ${realm}: blocked cookie delivery gives guidance and never issues credentials`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.control.blockCookies(); const page = await c.newPage(); await page.goto(c.origin + "/login");
      try { await expect(page.getByLabel("Email", { exact: true })).toBeVisible(); }
      catch { throw new Error(`Blocked-cookie sign-in form missing; ${await c.safeDiagnostics(page)}`); }
      await page.getByLabel("Email", { exact: true }).fill("fictional@example.com");
      await page.getByLabel("Password", { exact: true }).fill("fictional unused password");
      await page.getByRole("button", { name: "Sign in", exact: true }).click();
      await expect(page.getByText("Allow cookies for this site to stay signed in.")).toBeVisible();
      expect((await c.control.readSafeState()).liveSessionCount).toBe(0);
      expect(await c.persistentCredentialCount()).toBe(0);
    }, () => c.dispose());
  });
  test(`[adapter] ${realm}: a frozen tab reconciles the boundary before sending after resume`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(2); const cdp = await c.context.newCDPSession(c.pages[0]);
      await cdp.send("Page.setWebLifecycleState", { state: "frozen" });
      await c.signOut(c.pages[1]); const before = await c.control.readSafeState();
      await cdp.send("Page.setWebLifecycleState", { state: "active" }); await c.pages[0].bringToFront();
      await expect(c.pages[0].getByText("PHI-browser-sentinel")).toHaveCount(0);
      expect((await c.control.readSafeState()).resourceReadCount).toBe(before.resourceReadCount);
    }, () => c.dispose());
  });
  for (const failed of ["storage", "locks", "channel"] as const) {
    test(`[adapter] ${realm}: mid-session ${failed} loss clears rendered PHI`, async ({ browser }) => {
      const c = await sessionCase(browser, { realm, profile: "adapter" });
      await withCleanup(async () => {
        await c.openTabs(1);
        const before = await c.control.readSafeState();
        await c.pages[0].evaluate(which => {
          if (which === "storage") Storage.prototype.setItem = () => { throw new DOMException("Blocked"); };
          if (which === "locks") {
            const w = window as unknown as { deniedSessionLocks: number }; w.deniedSessionLocks = 0;
            navigator.locks.request = () => { w.deniedSessionLocks++; return Promise.reject(new DOMException("Blocked", "SecurityError")); };
          }
          if (which === "channel") BroadcastChannel.prototype.postMessage = () => { throw new DOMException("Blocked"); };
        }, failed);
        await c.expireAccessAndRead(c.pages[0]);
        await expect(c.pages[0].getByText("PHI-browser-sentinel")).toHaveCount(0);
        await expect(c.pages[0].getByText("Update your browser or allow site storage to sign in securely.")).toBeVisible();
        if (failed === "locks") {
          // No cookie writer may bypass a denied lock. Prove the bounded logout
          // coordination attempt as well as the rejected refresh attempt.
          await expect.poll(() => c.pages[0].evaluate(() => (window as unknown as { deniedSessionLocks: number }).deniedSessionLocks)).toBeGreaterThanOrEqual(2);
          expect((await c.control.readSafeState()).logoutCount).toBe(before.logoutCount);
        } else await expect.poll(async () => (await c.control.readSafeState()).logoutCount).toBeGreaterThan(before.logoutCount);
        // Channel failure is discovered while publishing the committed refresh.
        expect((await c.control.readSafeState()).rotationCount - before.rotationCount).toBe(failed === "channel" ? 1 : 0);
      }, () => c.dispose());
    });
  }
  test(`[adapter] ${realm}: opposite realm and native cookie mixtures have no resource authority`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(1); const before = await c.control.readSafeState();
      const wrong = realm === "user" ? "/admin/auth" : "/auth";
      const status = await c.refusalStatus(wrong + "/browser-context", { method: "POST",
        headers: { Origin: c.origin, "X-Session-Transport": "browser", "X-DossierMD-CSRF": "1" }, data: { action: "read" },
      });
      expect(status).toBe(400);
      expect((await c.control.readSafeState()).rotationCount).toBe(before.rotationCount);
    }, () => c.dispose());
  });
  test(`[adapter] ${realm}: explicit same-site API preflight permits only the reviewed browser origin`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      const page = await c.newPage(); await page.goto(c.origin + "/__session_fixture");
      const statuses = await page.evaluate(async auth => {
        const send = () => fetch("https://api.eu.dossiermd.test:7446" + auth + "/browser-context", {
          method: "POST", credentials: "include", headers: { "content-type": "application/json", "X-Session-Transport": "browser", "X-DossierMD-CSRF": "1" }, body: JSON.stringify({ action: "read" }),
        });
        const first = await send(); const second = await send();
        const a = await first.json(); const b = await second.json();
        return [first.status, second.status, a.context_id === b.context_id ? 1 : 0];
      }, prefix);
      expect(statuses).toEqual([200, 200, 1]);
    }, () => c.dispose());
  });
  test(`[adapter] ${realm}: a delayed domain query cannot render or refetch after logout`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(2); const held = await c.control.holdNextRecordHeaders();
      await c.pages[0].evaluate(path => {
        const link = document.querySelector<HTMLAnchorElement>(`a[href="${path}"]`);
        if (!link) throw new Error("Missing real domain navigation");
        // Home read the same records just now. Past the 15 s they stay fresh, this page reads them again.
        const now = Date.now; Date.now = () => now() + 16_000;
        link.click();
      }, realm === "user" ? "/history" : "/users");
      await held.waitCommitted(); await c.signOut(c.pages[1]);
      const before = await c.control.readSafeState(); await held.releaseHeaders();
      await expect(c.pages[0].getByText("PHI-browser-sentinel")).toHaveCount(0);
      await expect(c.pages[0].getByText("PHI-record-sentinel")).toHaveCount(0);
      expect((await c.control.readSafeState()).resourceReadCount).toBe(before.resourceReadCount);
    }, () => c.dispose());
  });
  test(`[adapter] ${realm}: delayed mutation completion cannot restore PHI or refetch after logout`, async ({ browser }) => {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(2);
      await c.pages[0].goto(c.origin + (realm === "user" ? "/settings" : "/users"));
      if (realm === "user") await expect(c.pages[0].getByLabel("Display name", { exact: true })).toBeVisible();
      else await expect(c.pages[0].getByText("PHI-record-sentinel", { exact: true })).toBeVisible();
      const held = await c.control.holdNextMutationHeaders();
      if (realm === "user") {
        await c.pages[0].getByLabel("Display name", { exact: true }).fill("PHI-late-profile");
        await c.pages[0].getByRole("button", { name: "Save profile", exact: true }).click();
      } else {
        // Deactivate needs a fresh UV passkey step-up. Answer the console's prompt with the
        // seeded operator's real credential in a virtual authenticator; the held mutation is the
        // PATCH the receipt rides on, so the late-completion assertions below are unchanged.
        await c.control.installOperatorPasskey(c.pages[0]);
        await c.pages[0].getByRole("button", { name: "Deactivate", exact: true }).first().click();
        await c.pages[0].getByRole("dialog").getByRole("button", { name: "Use passkey", exact: true }).click();
      }
      await held.waitCommitted(); await c.signOut(c.pages[1]);
      const before = await c.control.readSafeState(); await held.releaseHeaders();
      for (const sentinel of ["PHI-browser-sentinel", "PHI-record-sentinel", "PHI-late-profile"]) {
        await expect(c.pages[0].getByText(sentinel)).toHaveCount(0);
      }
      expect((await c.control.readSafeState()).resourceReadCount).toBe(before.resourceReadCount);
    }, () => c.dispose());
  });
}
