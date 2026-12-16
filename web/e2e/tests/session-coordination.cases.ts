/** Browser assertions, registered by the real HTTPS/scratch-PG session fixture.
 * No page routes are faked and no credentials/storage values are returned to reporters. */
import { expect, test, type Browser, type Page } from "../session-playwright";
import { withCleanup } from "./session-helpers";

type SafeState = {
  migrationReservationCount: number; legacyExchangeCount: number; liveSessionCount: number;
  revokedSessionCount: number; reuseNoticeCount: number; rotationCount: number; logoutCount: number;
};
export interface BrowserCoordinationCase {
  pages: Page[];
  control: {
    holdNextHeaders(path: string): Promise<{ waitCommitted(): Promise<void>; releaseHeaders(): Promise<void> }>;
    readSafeState(): Promise<SafeState>;
  };
  holdMutationLock(): Promise<{ release(): Promise<void> }>;
  openLegacyTabs(count: number): Promise<void>;
  openTabs(count: number): Promise<void>;
  expireAccessAndRead(page: Page): Promise<void>;
  signOut(page: Page, expectedBoundary?: string | null): Promise<void>;
  legacyCaptureCount(): Promise<number>;
  persistentCredentialCount(): Promise<number>;
  draftCopies(): Promise<number>;
  dispose(): Promise<void>;
}
export type BrowserCoordinationFixture = (browser: Browser, options: { realm: "user" | "admin"; profile: "adapter" }) => Promise<BrowserCoordinationCase>;

export function registerBrowserCoordinationCases(sessionCase: BrowserCoordinationFixture) {
  test("simultaneous first-load migration preserves both tabs through reload", async ({ browser }) => {
    const c = await sessionCase(browser, { realm: "user", profile: "adapter" });
    const gate = await c.holdMutationLock();
    await withCleanup(async () => {
      const held = await c.control.holdNextHeaders("/auth/legacy-exchange");
      await c.openLegacyTabs(2);
      expect(await c.legacyCaptureCount()).toBe(2);
      expect(await c.persistentCredentialCount()).toBe(0);
      await gate.release(); await held.waitCommitted();
      expect((await c.control.readSafeState()).migrationReservationCount).toBe(1);
      await held.releaseHeaders();
      for (const page of c.pages) await expect(page.getByText("PHI-browser-sentinel", { exact: true })).toBeVisible();
      const expected = { migrationReservationCount: 1, legacyExchangeCount: 1, liveSessionCount: 1, revokedSessionCount: 0, reuseNoticeCount: 0 };
      expect(await c.control.readSafeState()).toMatchObject(expected);
      expect(await c.draftCopies()).toBe(4);
      await Promise.all(c.pages.map((page) => page.reload()));
      for (const page of c.pages) await expect(page.getByText("PHI-browser-sentinel", { exact: true })).toBeVisible();
      expect(await c.control.readSafeState()).toMatchObject(expected);
      expect(await c.draftCopies()).toBe(4); expect(await c.persistentCredentialCount()).toBe(0);
    }, () => gate.release(), () => c.dispose());
  });
  for (const realm of ["user", "admin"] as const) {
    test(`${realm}: one rotation and one logout across tabs with real cookie headers`, async ({ browser }) => {
      const c = await sessionCase(browser, { realm, profile: "adapter" });
      await withCleanup(async () => {
        await c.openTabs(2);
        const before = await c.control.readSafeState();
        const held = await c.control.holdNextHeaders(realm === "user" ? "/auth/refresh" : "/admin/auth/refresh");
        await Promise.all(c.pages.map((page) => c.expireAccessAndRead(page)));
        await held.waitCommitted(); await held.releaseHeaders();
        for (const page of c.pages) await expect(page.getByText("PHI-browser-sentinel", { exact: true })).toBeVisible();
        expect((await c.control.readSafeState()).rotationCount - before.rotationCount).toBe(1);
        const boundary = await c.pages[0].evaluate(key => localStorage.getItem(key), realm === "user" ? "dm-session-boundary" : "dm-admin-session-boundary");
        await Promise.all(c.pages.map((page) => c.signOut(page, boundary)));
        for (const page of c.pages) await expect(page.getByText("PHI-browser-sentinel")).toHaveCount(0);
        await expect.poll(async () => (await c.control.readSafeState()).logoutCount - before.logoutCount).toBe(1);
        expect(await c.persistentCredentialCount()).toBe(0);
      }, () => c.dispose());
    });
  }
}
