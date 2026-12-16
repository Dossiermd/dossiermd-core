import { locks } from "node:worker_threads";
import { describe, expect, it, vi } from "vitest";
import { access, deferred, sessionHarness } from "./browserSession.testSupport";

// Node exposes this very LockManager as navigator.locks. Keep it native: the
// option validation and cancellation rules must not depend on our test double.
describe.each(["user", "admin"] as const)("%s coordinator with Node's native navigator.locks", (realm) => {
  it("refreshes normally without signing out on the availability probe", async () => {
    const h = sessionHarness(realm); h.session.dispose();
    const session = h.make({ locks: locks as unknown as LockManager });
    try {
      await session.bootstrap();
      h.setGeneration(2);
      expect(await session.refresh(session.snapshot())).toBe("ok");
      expect(h.count("refresh")).toBe(2);
      expect(h.count("logout")).toBe(0);
      expect(session.state()).toBe("active");
      expect(session.snapshot()?.access_token).toBe(access(2).access_token);
    } finally { session.dispose(); }
  });
  it("coalesces three tabs when refresh publications arrive separately per recipient", async () => {
    const h = sessionHarness(realm); h.session.dispose();
    const channels: BroadcastChannel[] = [];
    const make = () => h.make({ locks: locks as unknown as LockManager, createChannel: (name) => {
      const channel = h.browser.channel(name); channels.push(channel); return channel;
    } });
    const first = make(); const second = make(); const third = make();
    const syncCount = () => h.messages.filter((m) => (m as { kind: string }).kind === "sync").length;
    try {
      await first.bootstrap(); await second.bootstrap(); await third.bootstrap();
      const before = h.count("refresh");
      h.delayBroadcasts(); h.setGeneration(2);
      expect(await first.refresh(first.snapshot())).toBe("ok");
      const secondRefresh = second.refresh(second.snapshot());
      await vi.waitFor(() => expect(syncCount()).toBeGreaterThan(0));
      h.browser.deliverBroadcastsTo(channels[1]);
      expect(await secondRefresh).toBe("ok");
      expect(second.snapshot()?.refresh_generation).toBe(2);
      expect(third.snapshot()?.refresh_generation).toBe(1);
      const syncs = syncCount();
      const thirdRefresh = third.refresh(third.snapshot());
      await vi.waitFor(() => expect(syncCount() > syncs || h.count("refresh") - before > 1).toBe(true));
      h.browser.deliverBroadcastsTo(channels[2]);
      expect(await thirdRefresh).toBe("ok");
      expect(third.snapshot()?.refresh_generation).toBe(2);
      expect(h.count("refresh") - before).toBe(1);
      expect(h.pending("refresh")).toBeNull();
    } finally { first.dispose(); second.dispose(); third.dispose(); }
  });
  it("cancels a queued acquisition before a disposed coordinator can send", async () => {
    const h = sessionHarness(realm); h.session.dispose();
    const session = h.make({ locks: locks as unknown as LockManager });
    await session.bootstrap();
    const name = realm === "user" ? "dossiermd-auth-mutation" : "dossiermd-admin-auth-mutation";
    const entered = deferred<void>(); const release = deferred<void>();
    const held = locks.request(name, async () => { entered.resolve(); await release.promise; });
    await entered.promise;
    const refresh = session.refresh(session.snapshot());
    try {
      await vi.waitFor(async () => expect((await locks.query()).pending?.some((lock) => lock.name === name)).toBe(true));
      session.dispose(); await refresh;
    } finally { session.dispose(); release.resolve(); await held; await refresh; }
    expect((await locks.query()).pending?.some((lock) => lock.name === name)).toBe(false);
    expect(h.count("refresh")).toBe(1);
    expect(h.count("logout")).toBe(0);
  });
});
