import { test, expect } from "../session-playwright";
import { sessionCase, withCleanup } from "./session-helpers";
test("[adapter] explicit loopback proxy uses separate development cookies in both realms", async ({ browser }) => {
  for (const realm of ["user", "admin"] as const) {
    const c = await sessionCase(browser, { realm, profile: "adapter" });
    await withCleanup(async () => {
      await c.openTabs(1); await c.assertPrivateCookies();
      const hosted = await c.context.cookies(c.origin);
      expect(hosted.some(cookie => cookie.name.startsWith("__Host-"))).toBe(false);
      await c.signOut(c.pages[0]); expect(await c.persistentCredentialCount()).toBe(0);
    }, () => c.dispose());
  }
});
