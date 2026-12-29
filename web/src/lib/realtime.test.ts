import { QueryClient, QueryObserver, type QueryKey } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  HUB_DATA_DEBOUNCE_MS,
  HUB_DATA_SOURCES,
  applyFamilyEvent,
  awaitOwnRefresh,
  handleFamilyEvent,
  NEVER_AUTO_REFRESH,
  OWN_ECHO_WINDOW_MS,
  ownWrite,
  realtimeQueryKeys,
  refreshQuery,
  refreshRealtimeResources,
  resyncAll,
  setRealtimeStreamLive,
} from "./realtime";

// Seed inactive queries with data (no observers, so an invalidate only marks them — nothing
// refetches) and read back which ones a realtime refresh reached.
function seeded(...keys: QueryKey[]): QueryClient {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  for (const key of keys) qc.setQueryData(key, { seeded: true });
  return qc;
}

const invalidated = (qc: QueryClient, key: QueryKey) => qc.getQueryState(key)?.isInvalidated;

describe("realtime fan-out (the other family's open views must refresh)", () => {
  it("links refreshes the connected tree and family history of that family only", async () => {
    const qc = seeded(["connected-tree", "f1"], ["family-history", "f1"], ["connected-tree", "f2"]);
    await refreshRealtimeResources(qc, "f1", ["links"]);
    expect(invalidated(qc, ["connected-tree", "f1"])).toBe(true);
    expect(invalidated(qc, ["family-history", "f1"])).toBe(true);
    expect(invalidated(qc, ["connected-tree", "f2"])).toBe(false);
  });

  it("tree refreshes the connected tree, hereditary risk, not family history", async () => {
    const qc = seeded(
      ["connected-tree", "f1"],
      ["hereditary-risk", "f1", "m1"],
      ["family-history", "f1"],
    );
    await refreshRealtimeResources(qc, "f1", ["tree"]);
    expect(invalidated(qc, ["connected-tree", "f1"])).toBe(true);
    expect(invalidated(qc, ["hereditary-risk", "f1", "m1"])).toBe(true);
    expect(invalidated(qc, ["family-history", "f1"])).toBe(false);
    // The server names it when kinship changed.
    await refreshRealtimeResources(qc, "f1", ["family-history"]);
    expect(invalidated(qc, ["family-history", "f1"])).toBe(true);
  });

  // A record's hereditary flag, onset or privacy changes every relative's risk list.
  it("records refreshes hereditary risk for every subject of that family only", async () => {
    const qc = seeded(
      ["hereditary-risk", "f1", "m1"], ["hereditary-risk", "f1", "m2"], ["family-history", "f1", "m1"],
      ["hereditary-risk", "f2", "m9"],
    );
    await refreshRealtimeResources(qc, "f1", ["records"]);
    expect(invalidated(qc, ["hereditary-risk", "f1", "m1"])).toBe(true);
    expect(invalidated(qc, ["hereditary-risk", "f1", "m2"])).toBe(true);
    expect(invalidated(qc, ["family-history", "f1", "m1"])).toBe(true);
    expect(invalidated(qc, ["hereditary-risk", "f2", "m9"])).toBe(false);
  });

  it("shares refreshes family history (every subject) and the sharing overview", async () => {
    const qc = seeded(["family-history", "f1"], ["family-history", "f1", "m2"], ["shares-overview", "f1"]);
    await refreshRealtimeResources(qc, "f1", ["shares"]);
    expect(invalidated(qc, ["family-history", "f1"])).toBe(true);
    expect(invalidated(qc, ["family-history", "f1", "m2"])).toBe(true);
    expect(invalidated(qc, ["shares-overview", "f1"])).toBe(true);
  });

  it("connections refreshes the sharing overview", async () => {
    const qc = seeded(["connections", "f1"], ["shares-overview", "f1"]);
    await refreshRealtimeResources(qc, "f1", ["connections"]);
    expect(invalidated(qc, ["connections", "f1"])).toBe(true);
    expect(invalidated(qc, ["shares-overview", "f1"])).toBe(true);
  });

  it("report schedules refresh the family's sharing overview", async () => {
    const qc = seeded(["report-schedules", "f1"], ["shares-overview", "f1"], ["shares-overview", "f2"]);
    await refreshRealtimeResources(qc, "f1", ["report-schedules"]);
    expect(invalidated(qc, ["report-schedules", "f1"])).toBe(true);
    expect(invalidated(qc, ["shares-overview", "f1"])).toBe(true);
    expect(invalidated(qc, ["shares-overview", "f2"])).toBe(false);
  });

  it("break-glass refreshes every emergency view but never the one-time outgoing link", async () => {
    const qc = seeded(
      ["break-glass-grants", "f1"],
      ["break-glass-requests", "f1"],
      ["break-glass-available", "f1", "c1"],
      ["shares-overview", "f1"],
      ["break-glass-outgoing", "f1", "c1"],
    );
    await refreshRealtimeResources(qc, "f1", ["break-glass"]);
    expect(invalidated(qc, ["break-glass-grants", "f1"])).toBe(true);
    expect(invalidated(qc, ["break-glass-requests", "f1"])).toBe(true);
    expect(invalidated(qc, ["break-glass-available", "f1", "c1"])).toBe(true);
    expect(invalidated(qc, ["shares-overview", "f1"])).toBe(true);
    // Its GET releases a one-time (possibly Tier-2) capability URL — never auto-refetched.
    expect(invalidated(qc, ["break-glass-outgoing", "f1", "c1"])).toBe(false);
    expect(realtimeQueryKeys("break-glass", "f1").map((k) => k[0])).not.toContain("break-glass-outgoing");
  });

  it("a resource with no fan-out entry refreshes just its own key and never throws", async () => {
    expect(realtimeQueryKeys("journal", "f1")).toEqual([["journal", "f1"]]);
    const qc = seeded(["journal", "f1"], ["family-history", "f1"]);
    await expect(refreshRealtimeResources(qc, "f1", ["journal", "shares"])).resolves.toBeUndefined();
    expect(invalidated(qc, ["journal", "f1"])).toBe(true);
    expect(invalidated(qc, ["family-history", "f1"])).toBe(true);
  });

  it("members refreshes every person page of that family", async () => {
    const qc = seeded(["member", "f1", "m1"], ["member", "f1", "m2"], ["member", "f2", "m9"]);
    await refreshRealtimeResources(qc, "f1", ["members"]);
    expect(invalidated(qc, ["member", "f1", "m1"])).toBe(true);
    expect(invalidated(qc, ["member", "f1", "m2"])).toBe(true);
    expect(invalidated(qc, ["member", "f2", "m9"])).toBe(false);
  });

  it("a corrected birth date refreshes the measurement summary, which depends on age", async () => {
    const qc = seeded(["members", "f1"], ["measurements", "f1", "m1", "summary"], ["measurements", "f2"]);
    await refreshRealtimeResources(qc, "f1", ["members"]);
    expect(invalidated(qc, ["members", "f1"])).toBe(true);
    expect(invalidated(qc, ["measurements", "f1", "m1", "summary"])).toBe(true);
    expect(invalidated(qc, ["measurements", "f2"])).toBe(false);
  });

  it("treats a resource named like an Object.prototype member as having no fan-out", () => {
    expect(realtimeQueryKeys("constructor", "f1")).toEqual([["constructor", "f1"]]);
    expect(realtimeQueryKeys("toString", "f1")).toEqual([["toString", "f1"]]);
  });

  it("never yields a side-effecting prefix, even as the resource itself", () => {
    expect(NEVER_AUTO_REFRESH).toEqual(["break-glass-outgoing", "extract"]);
    expect(realtimeQueryKeys("extract", "f1")).toEqual([]);
    expect(realtimeQueryKeys("break-glass-outgoing", "f1")).toEqual([]);
  });

  it("refreshes a view shared by several resources once, not once per resource", async () => {
    const qc = seeded(["shares-overview", "f1"]);
    const cancel = vi.spyOn(qc, "cancelQueries");
    // Both fan out to the sharing overview (a disconnect publishes both at once).
    await refreshRealtimeResources(qc, "f1", ["shares", "connections"]);
    const overview = JSON.stringify(["shares-overview", "f1"]);
    expect(cancel.mock.calls.filter(([f]) => JSON.stringify(f?.queryKey) === overview)).toHaveLength(1);
  });
});

describe("resyncAll (reconnect: events published while the stream was down are lost)", () => {
  it("invalidates everything except keys whose GET has side effects", async () => {
    const qc = seeded(["records", "f1"], ["break-glass-outgoing", "f1", "c1"], ["extract", "f1", "d1"]);
    await resyncAll(qc);
    expect(invalidated(qc, ["records", "f1"])).toBe(true);
    expect(invalidated(qc, ["break-glass-outgoing", "f1", "c1"])).toBe(false);
    expect(invalidated(qc, ["extract", "f1", "d1"])).toBe(false);
  });
});

describe("cancel-then-invalidate (a pre-revocation response must not be cached as fresh)", () => {
  it("a response already in flight when the event arrives cannot repopulate the query", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    let resolve!: (v: unknown) => void;
    // Inactive, no data: TanStack's invalidate would dedupe onto this fetch, not cancel it.
    // The .catch keeps the expected CancelledError from surfacing as an unhandled rejection.
    const pending = qc
      .fetchQuery({ queryKey: ["family-history", "f1"], queryFn: () => new Promise((r) => (resolve = r)) })
      .catch((e: unknown) => e);
    await refreshRealtimeResources(qc, "f1", ["shares"]);
    resolve({ entries: [{ title: "revoked" }] });
    await pending;
    await new Promise((r) => setTimeout(r, 0));
    expect(qc.getQueryData(["family-history", "f1"])).toBeUndefined();
  });

  it("refreshQuery cancels a single in-flight key before invalidating it", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    let resolve!: (v: unknown) => void;
    const pending = qc
      .fetchQuery({ queryKey: ["connections", "f1"], queryFn: () => new Promise((r) => (resolve = r)) })
      .catch((e: unknown) => e);
    await refreshQuery(qc, ["connections", "f1"]);
    resolve(["stale"]);
    await pending;
    await new Promise((r) => setTimeout(r, 0));
    expect(qc.getQueryData(["connections", "f1"])).toBeUndefined();
  });

  it("an OPEN view whose first load is in flight ends with the post-change response", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const flush = () => new Promise((r) => setTimeout(r, 0));
    const resolvers: ((v: unknown) => void)[] = [];
    const queryFn = vi.fn(() => new Promise((r) => resolvers.push(r)));
    // Subscribed = the page is on screen. Invalidating first would dedupe onto this in-flight
    // fetch and cache its pre-revoke answer; the order (cancel, then invalidate) is the fix.
    const unsubscribe = new QueryObserver(qc, { queryKey: ["family-history", "f1"], queryFn }).subscribe(() => {});
    await flush();
    expect(queryFn).toHaveBeenCalledTimes(1);

    const refreshed = refreshRealtimeResources(qc, "f1", ["shares"]);
    await flush();
    resolvers[0]({ v: "pre-revoke" });
    await flush();
    resolvers[1]?.({ v: "post-revoke" });
    await refreshed;

    expect(queryFn).toHaveBeenCalledTimes(2);
    expect(qc.getQueryData(["family-history", "f1"])).toEqual({ v: "post-revoke" });
    unsubscribe();
  });
});

// One measurement write refetched every open measurement view TWICE — once from the
// write's own invalidation and once from the server's SSE echo of it. The echo carries no origin,
// so the tab absorbs it: exactly while its own write is in flight, and once, for a short window,
// after a write that started on a live stream and whose echo hadn't arrived yet.
describe("own-write echo coalescing", () => {
  const flush = () => new Promise((r) => setTimeout(r, 0));
  let qc: QueryClient;
  let unsubscribes: (() => void)[] = [];

  // An open view, fetched once, whose refetches the test counts.
  async function openView(queryKey: QueryKey) {
    const queryFn = vi.fn(async () => ["r"]);
    unsubscribes.push(new QueryObserver(qc, { queryKey, queryFn }).subscribe(() => {}));
    await flush();
    expect(queryFn).toHaveBeenCalledTimes(1);
    return queryFn;
  }
  const event = (familyId = "f1", resource = "measurements") => handleFamilyEvent(qc, familyId, resource, true);
  const foreign = () => handleFamilyEvent(qc, "f1", "measurements");
  // A write whose response the test releases by hand.
  function held<T>(): { send: () => Promise<T>; resolve: (v: T) => void; reject: (e: unknown) => void } {
    let resolve!: (v: T) => void;
    let reject!: (e: unknown) => void;
    const p = new Promise<T>((res, rej) => {
      resolve = res;
      reject = rej;
    });
    return { send: () => p, resolve, reject };
  }

  beforeEach(() => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    setRealtimeStreamLive(true);
  });
  afterEach(() => {
    unsubscribes.forEach((u) => u());
    unsubscribes = [];
    setRealtimeStreamLive(false);
    vi.useRealTimers();
  });

  it("a receipt replay refreshes once and cannot swallow the next foreign event", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    await ownWrite(qc, "f1", "measurements", async () => ({ id: "saved-1", idempotent_replay: true }),
      (created) => !created.idempotent_replay);
    await flush();
    expect(view).toHaveBeenCalledTimes(2);
    event(); await flush();
    expect(view).toHaveBeenCalledTimes(3);
  });

  it("replay_refunds_an_expectation_spent_on_an_earlier_writes_echo", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    await ownWrite(qc, "f1", "measurements", async () => "a");
    await flush();
    const b = held<{ idempotent_replay: true }>();
    const pending = ownWrite(qc, "f1", "measurements", b.send, (created) => !created.idempotent_replay);
    event(); await flush();
    expect(view).toHaveBeenCalledTimes(2);
    b.resolve({ idempotent_replay: true }); await pending; await flush();
    expect(view).toHaveBeenCalledTimes(3);
    event(); await flush();
    expect(view).toHaveBeenCalledTimes(4);
  });

  it("foreign_event_during_replay_is_covered_by_its_refresh", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    const b = held<{ idempotent_replay: true }>();
    const pending = ownWrite(qc, "f1", "measurements", b.send, (created) => !created.idempotent_replay);
    event(); await flush();
    expect(view).toHaveBeenCalledTimes(1);
    b.resolve({ idempotent_replay: true }); await pending; await flush();
    expect(view).toHaveBeenCalledTimes(2);
    event(); await flush();
    expect(view).toHaveBeenCalledTimes(3);
  });

  it("someone else's change inside the window is applied when the own echo was lost", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    await ownWrite(qc, "f1", "measurements", async () => "ok");
    await flush();
    expect(view).toHaveBeenCalledTimes(2);
    foreign();
    await flush();
    expect(view).toHaveBeenCalledTimes(3);
    event(); // the late echo is still this tab's own
    await flush();
    expect(view).toHaveBeenCalledTimes(3);
  });

  it("a view still on its first load is waited for, then read once more", async () => {
    const answers: ((rows: string[]) => void)[] = [];
    const read = vi.fn(() => new Promise<string[]>((resolve) => answers.push(resolve)));
    const key = ["nutrition", "f1"];
    unsubscribes.push(new QueryObserver(qc, { queryKey: key, queryFn: read }).subscribe(() => {}));
    await ownWrite(qc, "f1", "nutrition", async () => "ok");
    let landed = false;
    const wait = awaitOwnRefresh(qc, key).then(() => (landed = true));
    await flush();
    expect(landed).toBe(false);
    answers[0]([]); // read before the write
    await wait;
    await flush();
    expect(read).toHaveBeenCalledTimes(2);
    answers[1](["new entry"]);
    await flush();
    expect(qc.getQueryData(key)).toEqual(["new entry"]);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("awaitOwnRefresh waits for a loaded list while another view is still loading", async () => {
    const answers: ((rows: string[]) => void)[] = [];
    const list = vi.fn(() => new Promise<string[]>((resolve) => answers.push(resolve)));
    const slow = vi.fn(() => new Promise<string[]>(() => {}));
    const key = ["measurements", "f1", "mood"];
    unsubscribes.push(new QueryObserver(qc, { queryKey: key, queryFn: list }).subscribe(() => {}));
    answers[0](["old"]);
    await flush();
    unsubscribes.push(new QueryObserver(qc, { queryKey: ["measurements", "f1"], queryFn: slow }).subscribe(() => {}));
    await ownWrite(qc, "f1", "measurements", async () => "ok");
    const fresh = awaitOwnRefresh(qc, key).then(() => qc.getQueryData(key));
    await flush();
    answers[1](["new"]);
    expect(await fresh).toEqual(["new"]);
    expect(list).toHaveBeenCalledTimes(2);
    expect(slow).toHaveBeenCalledTimes(1);
  });

  it("someone else's changes never restart a first load, however many arrive", async () => {
    const read = vi.fn(() => new Promise<string[]>(() => {}));
    unsubscribes.push(new QueryObserver(qc, { queryKey: ["measurements", "f1"], queryFn: read }).subscribe(() => {}));
    foreign(); foreign();
    await flush();
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("someone else's change is applied while an own write is in flight", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    const w = held<string>();
    const p = ownWrite(qc, "f1", "measurements", w.send);
    foreign();
    await flush();
    expect(view).toHaveBeenCalledTimes(2);
    w.resolve("ok");
    await p;
  });

  it("a write that changes several resources refreshes each once", async () => {
    const readings = await openView(["measurements", "f1", "m1"]);
    const runs = await openView(["import-runs", "f1"]);
    const send = vi.fn(async () => ({ created: 0 }));
    // Nothing new in the file: the server sends `import-runs` only.
    await ownWrite(qc, "f1", ["measurements", "import-runs"], send,
      (run, resource) => resource === "import-runs" || run.created > 0);
    event("f1", "import-runs");
    await flush();
    expect(send).toHaveBeenCalledTimes(1);
    expect(readings).toHaveBeenCalledTimes(2);
    expect(runs).toHaveBeenCalledTimes(2);
    event(); // no reading echo is owed
    await flush();
    expect(readings).toHaveBeenCalledTimes(3);
  });

  it("(a) an echo arriving after the response does not refetch a second time", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    await expect(ownWrite(qc, "f1", "measurements", async () => "ok")).resolves.toBe("ok");
    event();
    await flush();
    expect(view).toHaveBeenCalledTimes(2);
  });

  it("(b) an echo arriving mid-flight is absorbed; the local refresh after it is the one refetch", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    const w = held<string>();
    const p = ownWrite(qc, "f1", "measurements", w.send);
    event();
    await flush();
    expect(view).toHaveBeenCalledTimes(1);
    w.resolve("ok");
    await p;
    await flush();
    expect(view).toHaveBeenCalledTimes(2);
    // Its echo was consumed mid-flight, so the next event is someone else's change.
    event();
    await flush();
    expect(view).toHaveBeenCalledTimes(3);
  });

  it("(c) a failed write replays an event it absorbed, and rethrows the ORIGINAL error", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    const err = new Error("422");
    const w = held<string>();
    const p = ownWrite(qc, "f1", "measurements", w.send);
    event();
    w.reject(err);
    await expect(p).rejects.toBe(err);
    await flush();
    expect(view).toHaveBeenCalledTimes(2);
  });

  it("(d) a failed write with no event refreshes nothing", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    await expect(
      ownWrite(qc, "f1", "measurements", async () => {
        throw new Error("offline");
      }),
    ).rejects.toThrow("offline");
    await flush();
    expect(view).toHaveBeenCalledTimes(1);
  });

  it("(e) a foreign event after the absorbed echo still refetches", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    await ownWrite(qc, "f1", "measurements", async () => "ok");
    event();
    await flush();
    event();
    await flush();
    expect(view).toHaveBeenCalledTimes(3);
  });

  it("(f) an echo owed for longer than the window is no longer absorbed", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const view = await openView(["measurements", "f1", "m1"]);
    await ownWrite(qc, "f1", "measurements", async () => "ok");
    await flush();
    vi.setSystemTime(Date.now() + OWN_ECHO_WINDOW_MS + 1);
    event();
    await flush();
    expect(view).toHaveBeenCalledTimes(3);
  });

  it("(g) a write made while the stream was down expects no echo", async () => {
    setRealtimeStreamLive(false);
    const view = await openView(["measurements", "f1", "m1"]);
    await ownWrite(qc, "f1", "measurements", async () => "ok");
    setRealtimeStreamLive(true);
    event();
    await flush();
    expect(view).toHaveBeenCalledTimes(3);
  });

  it("(h) a stream drop forgets every owed echo", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    await ownWrite(qc, "f1", "measurements", async () => "ok");
    setRealtimeStreamLive(false);
    setRealtimeStreamLive(true);
    event();
    await flush();
    expect(view).toHaveBeenCalledTimes(3);
  });

  it("(i) an owed echo is scoped to its own family and resource", async () => {
    const f1 = await openView(["measurements", "f1", "m1"]);
    const f2 = await openView(["measurements", "f2", "m1"]);
    const bell = await openView(["notifications", "f1"]);
    await ownWrite(qc, "f1", "measurements", async () => "ok");
    event("f2", "measurements");
    event("f1", "notifications");
    await flush();
    expect(f1).toHaveBeenCalledTimes(2); // its own local refresh only
    expect(f2).toHaveBeenCalledTimes(2);
    expect(bell).toHaveBeenCalledTimes(2);
  });

  it("(j) overlapping writes expect exactly as many echoes as live-started writes", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    await Promise.all([
      ownWrite(qc, "f1", "measurements", async () => "a"),
      ownWrite(qc, "f1", "measurements", async () => "b"),
    ]);
    await flush();
    expect(view).toHaveBeenCalledTimes(3); // two local refreshes
    event();
    event();
    await flush();
    expect(view).toHaveBeenCalledTimes(3);
    event();
    await flush();
    expect(view).toHaveBeenCalledTimes(4);
  });

  // A failed write publishes nothing, so an event absorbed in its name was another write's echo
  // or a foreign change — it must give that expectation back, or an echo that already arrived
  // stays "owed" and swallows the next foreign change (e.g. a double-clicked delete whose second
  // DELETE 404s after the first commits).
  it("(n) a failed write whose expected echo was spent on an earlier write's owes nothing", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    await ownWrite(qc, "f1", "measurements", async () => "a"); // A: its echo still owed
    await flush();
    const err = new Error("404");
    const b = held<string>();
    const p = ownWrite(qc, "f1", "measurements", b.send);
    event(); // A's echo lands while B is in flight
    b.reject(err);
    await expect(p).rejects.toBe(err);
    await flush();
    const settled = view.mock.calls.length;
    event(); // every echo was delivered: this one is someone else's change
    await flush();
    expect(view).toHaveBeenCalledTimes(settled + 1);
  });

  it("(o) the same when the successful write's response lands after its echo", async () => {
    const view = await openView(["measurements", "f1", "m1"]);
    const a = held<string>();
    const b = held<string>();
    const pa = ownWrite(qc, "f1", "measurements", a.send);
    const pb = ownWrite(qc, "f1", "measurements", b.send);
    event(); // A's echo, both still in flight
    a.resolve("a");
    await pa;
    const err = new Error("404");
    b.reject(err);
    await expect(pb).rejects.toBe(err);
    await flush();
    const settled = view.mock.calls.length;
    event();
    await flush();
    expect(view).toHaveBeenCalledTimes(settled + 1);
  });

  it("(k) the local refresh reaches every measurement view of the family, and no other family's", async () => {
    // Seeded, inactive: an invalidate only marks them, so the test reads back which it reached.
    const keys: QueryKey[] = [
      ["measurements", "f1", "dashboard-probe"],
      ["measurements", "f1", "signals", "2026-09-01"],
      ["measurements", "f1", "m1", "series", "weight", "", "2026-09-01", ""],
      ["measurements", "f2", "m1"],
    ];
    for (const k of keys) qc.setQueryData(k, { seeded: true });
    await ownWrite(qc, "f1", "measurements", async () => "ok");
    await flush();
    expect(keys.slice(0, 3).every((k) => invalidated(qc, k))).toBe(true);
    expect(invalidated(qc, ["measurements", "f2", "m1"])).toBe(false);
  });

  it("(m) awaitOwnRefresh waits for the refresh ownWrite started, without a request of its own", async () => {
    const resolvers: ((v: unknown) => void)[] = [];
    const view = vi.fn(() => new Promise((r) => resolvers.push(r)));
    unsubscribes.push(
      new QueryObserver(qc, { queryKey: ["measurements", "f1", "m1", "water"], queryFn: view }).subscribe(() => {}),
    );
    await flush();
    resolvers[0](["before"]);
    await flush();
    await ownWrite(qc, "f1", "measurements", async () => "ok");
    let landed = false;
    const wait = awaitOwnRefresh(qc, ["measurements", "f1", "m1", "water"]).then(() => (landed = true));
    await flush();
    expect(landed).toBe(false); // the refetch is still in flight
    resolvers[1](["after"]);
    await wait;
    expect(qc.getQueryData(["measurements", "f1", "m1", "water"])).toEqual(["after"]);
    expect(view).toHaveBeenCalledTimes(2);
    // Nothing in flight: resolves at once and fetches nothing.
    await awaitOwnRefresh(qc, ["measurements", "f1", "m1", "water"]);
    expect(view).toHaveBeenCalledTimes(2);
  });

  it("(l) applyFamilyEvent keeps the bridge's per-resource rules", async () => {
    qc = seeded(
      ["connected-tree", "f1"],
      ["family-history", "f1"],
      ["extract", "f1", "d1"],
      ["records", "f1"],
      ["record-explanation-source", "f1", "r1"],
      ["record-explanations", "f1"],
      ["feature-flags"],
    );
    applyFamilyEvent(qc, "f1", "links");
    applyFamilyEvent(qc, "f1", "extract");
    await flush();
    expect(invalidated(qc, ["connected-tree", "f1"])).toBe(true);
    expect(invalidated(qc, ["family-history", "f1"])).toBe(true);
    // Its GET re-runs an extraction (a POST) — never refreshed, whatever name is published.
    expect(invalidated(qc, ["extract", "f1", "d1"])).toBe(false);
    expect(invalidated(qc, ["feature-flags"])).toBe(false);
    applyFamilyEvent(qc, "f1", "records");
    applyFamilyEvent(qc, "f1", "billing");
    await flush();
    expect(invalidated(qc, ["records", "f1"])).toBe(true);
    expect(invalidated(qc, ["record-explanation-source", "f1", "r1"])).toBe(true);
    expect(invalidated(qc, ["record-explanations", "f1"])).toBe(true);
    expect(invalidated(qc, ["feature-flags"])).toBe(true);
  });
});

describe("hubs (layouts + their data follow every source)", () => {
  it("a hubs event refreshes layouts and the data resolved from them", async () => {
    const qc = seeded(["hubs", "f1", "hub", "h1"], ["hub-data", "f1", "m1", "hub:h1", "90d"]);
    await refreshRealtimeResources(qc, "f1", ["hubs"]);
    expect(invalidated(qc, ["hubs", "f1", "hub", "h1"])).toBe(true);
    expect(invalidated(qc, ["hub-data", "f1", "m1", "hub:h1", "90d"])).toBe(true);
  });

  it("a records event refreshes the hub list (virtual hubs follow conditions)", async () => {
    const qc = seeded(["hubs", "f1", "list", "m1"], ["hubs", "f2", "list", "m1"]);
    await refreshRealtimeResources(qc, "f1", ["records"]);
    expect(invalidated(qc, ["hubs", "f1", "list", "m1"])).toBe(true);
    expect(invalidated(qc, ["hubs", "f2", "list", "m1"])).toBe(false);
  });

  it("names exactly the spec's data sources (plus reference ranges)", () => {
    expect([...HUB_DATA_SOURCES].sort()).toEqual(
      [
        "assessments",
        "checkins",
        "doses",
        "episodes",
        "events",
        "journal",
        "lab-panels",
        "measurement-annotations",
        "measurements",
        "metric-ranges",
        "nutrition",
        "sleep",
        "stand-tests",
        "supplements",
        "workouts",
      ].sort(),
    );
  });

  it("every data source invalidates that family's hub data and series catalog only, after the debounce", () => {
    vi.useFakeTimers();
    try {
      for (const resource of HUB_DATA_SOURCES) {
        const qc = seeded(
          ["hub-data", "f1", "m1", "hub:h1", "90d"],
          ["hub-series", "f1", "m1"],
          ["hub-data", "f2", "m1", "hub:h1", "90d"],
        );
        applyFamilyEvent(qc, "f1", resource);
        vi.advanceTimersByTime(HUB_DATA_DEBOUNCE_MS);
        expect(invalidated(qc, ["hub-data", "f1", "m1", "hub:h1", "90d"]), resource).toBe(true);
        expect(invalidated(qc, ["hub-series", "f1", "m1"]), resource).toBe(true);
        expect(invalidated(qc, ["hub-data", "f2", "m1", "hub:h1", "90d"]), resource).toBe(false);
      }
    } finally {
      vi.useRealTimers();
    }
  });

  it("coalesces a burst (a CGM stream) into ONE hub refresh per 2 s", () => {
    vi.useFakeTimers();
    try {
      const qc = seeded(["hub-data", "f1", "m1", "hub:h1", "90d"]);
      const spy = vi.spyOn(qc, "invalidateQueries");
      for (let i = 0; i < 10; i++) applyFamilyEvent(qc, "f1", "measurements");
      const hubCalls = () =>
        spy.mock.calls.filter(([f]) => (f as { queryKey?: unknown[] })?.queryKey?.[0] === "hub-data").length;
      vi.advanceTimersByTime(HUB_DATA_DEBOUNCE_MS - 1);
      expect(hubCalls()).toBe(0);
      vi.advanceTimersByTime(1);
      expect(hubCalls()).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("current target-family policy", () => {
  it.each(["billing", "usage", "members", "memberships", "profile"])("retires a pre-%s flag response before invalidation", async resource => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const key = ["feature-flags", "login", "B"];
    let release!: (flags: Record<string, boolean>) => void;
    const pending = qc.fetchQuery({ queryKey: key, queryFn: () => new Promise(resolve => { release = resolve; }) }).catch(error => error);
    applyFamilyEvent(qc, "B", resource);
    release({ public_api: true });
    await pending;
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(qc.getQueryData(key)).toBeUndefined();
  });
});

describe("record ↔ document association fan-out", () => {
  it("a documents event refreshes every list, document detail and record-side panel", async () => {
    const { realtimeQueryKeys: keys } = await import("./realtime");
    expect(keys("documents", "family-a")).toEqual(
      expect.arrayContaining([
        ["documents", "family-a"],
        ["collections", "family-a"],
        ["document", "family-a"],
        ["record-document-links", "family-a"],
      ]),
    );
    // Never the large per-study read: a study upload publishes one event per file.
    expect(keys("documents", "family-a")).not.toContainEqual(["collection", "family-a"]);
    // A deleted record clears its open linked-documents panel too.
    expect(keys("records", "family-a")).toEqual(
      expect.arrayContaining([["record-document-links", "family-a"]]),
    );
  });
});
