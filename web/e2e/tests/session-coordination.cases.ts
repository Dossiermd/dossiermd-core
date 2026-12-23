/** Browser assertions, registered by the real HTTPS/scratch-PG session fixture.
 * No page routes are faked and no credentials/storage values are returned to reporters. */
import { expect, test, type Browser, type Page } from "../session-playwright";
import { withCleanup } from "./session-helpers";

type SafeState = {
  liveSessionCount: number;
  revokedSessionCount: number; reuseNoticeCount: number; rotationCount: number; logoutCount: number;
};
export interface BrowserCoordinationCase {
  pages: Page[];
  control: {
    holdNextHeaders(path: string): Promise<{ waitCommitted(): Promise<void>; releaseHeaders(): Promise<void> }>;
    readSafeState(): Promise<SafeState>;
  };
  holdMutationLock(): Promise<{ release(): Promise<void> }>;
  openTabs(count: number): Promise<void>;
  expireAccessAndRead(page: Page): Promise<void>;
  signOut(page: Page, expectedBoundary?: string | null): Promise<void>;
  persistentCredentialCount(): Promise<number>;
  draftCopies(): Promise<number>;
  dispose(): Promise<void>;
}
export type BrowserCoordinationFixture = (browser: Browser, options: { realm: "user" | "admin"; profile: "adapter" }) => Promise<BrowserCoordinationCase>;

export function registerBrowserCoordinationCases(sessionCase: BrowserCoordinationFixture) {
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
