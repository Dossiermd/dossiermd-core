// Which views a realtime event refreshes (lib/realtime.ts fan-out, own-write echoes, the
// reconnect resync). The stream's own healing — minting, backoff, refusals — is pinned by
// RealtimeBridge.test.tsx, which needs the REAL api module this file mocks, so the two suites
// cannot share a file.
import { QueryClient, QueryClientProvider, QueryObserver, type QueryKey } from "@tanstack/react-query";
import { cleanup, render } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { eventOrigin } from "@/lib/eventOrigin";
import { ownWrite, setRealtimeStreamLive } from "@/lib/realtime";
import { RealtimeBridge } from "./RealtimeBridge";

vi.mock("@/lib/api", async (importOriginal) => {
  const { sessionIdentity, LOCAL_PHI_CLEARED_EVENT } = await importOriginal<typeof import("@/lib/api")>();
  return {
    sessionIdentity,
    LOCAL_PHI_CLEARED_EVENT,
    ApiError: class ApiError extends Error {},
    mintEventStreamUrl: vi.fn(async () => "http://x/events?ticket=t"),
  };
});
// Tests that need a new user object (sign-out, a refreshed /me, a changed family set) replace
// `auth.user` and re-render.
type TestUser = { id: string; units: { id: string }[] };
const auth: { user: TestUser | null; refreshUser: () => void } = { user: null, refreshUser: vi.fn() };
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => auth }));

// Records every stream the bridge opens so a test can drive its handlers.
class FakeEventSource {
  onmessage: ((e: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  listeners: Record<string, (e: { data: string }) => void> = {};
  close = vi.fn();
  constructor(public url: string) {
    streams.push(this);
  }
  addEventListener(type: string, listener: (e: { data: string }) => void) {
    this.listeners[type] = listener;
  }
  /** The stream opened: the server pings at once (app/api/events.py). */
  open() {
    this.listeners.ping({ data: "{}" });
  }
}
let streams: FakeEventSource[] = [];

let rerenderBridge: () => void = () => {};

function mount(...seed: QueryKey[]): QueryClient {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  for (const key of seed) qc.setQueryData(key, { seeded: true });
  const ui = () => (
    <QueryClientProvider client={qc}>
      <RealtimeBridge />
    </QueryClientProvider>
  );
  const { rerender } = render(ui());
  rerenderBridge = () => rerender(ui());
  return qc;
}

// An open view (a subscribed observer) whose refetches the test can count.
function openView(qc: QueryClient, queryKey: QueryKey) {
  const queryFn = vi.fn(async () => ["r"]);
  const unsubscribe = new QueryObserver(qc, { queryKey, queryFn }).subscribe(() => {});
  return { queryFn, unsubscribe };
}

const send = (ev: object) => streams[streams.length - 1].onmessage!({ data: JSON.stringify(ev) });
const invalidated = (qc: QueryClient, key: QueryKey) => qc.getQueryState(key)?.isInvalidated;
const flush = () => new Promise((r) => setTimeout(r, 0));

beforeEach(() => {
  streams = [];
  auth.user = { id: "u", units: [{ id: "f1" }, { id: "f2" }] };
  auth.refreshUser = vi.fn();
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  cleanup();
  // Own-write echo bookkeeping is module state (lib/realtime.ts) — never let it leak.
  setRealtimeStreamLive(false);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("RealtimeBridge", () => {
  it("a user-scoped devices event probes the session and refreshes the devices list", async () => {
    const qc = mount(["devices"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    send({ resource: "devices", family_id: "f1" });
    expect(auth.refreshUser).not.toHaveBeenCalled();
    expect(invalidated(qc, ["devices"])).toBe(false);

    send({ resource: "devices" });
    expect(auth.refreshUser).toHaveBeenCalledTimes(1);
    expect(invalidated(qc, ["devices"])).toBe(true);
  });

  it("a links event refreshes the connected tree and family history", async () => {
    const qc = mount(["connected-tree", "f1"], ["family-history", "f1"], ["links", "f1", "c1"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    send({ resource: "links", family_id: "f1" });
    await vi.waitFor(() => {
      expect(invalidated(qc, ["connected-tree", "f1"])).toBe(true);
      expect(invalidated(qc, ["family-history", "f1"])).toBe(true);
      expect(invalidated(qc, ["links", "f1", "c1"])).toBe(true);
    });
  });

  it("a break-glass event reaches the emergency views (X-BGSSE)", async () => {
    const qc = mount(["break-glass-requests", "f1"], ["break-glass-outgoing", "f1", "c1"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    send({ resource: "break-glass", family_id: "f1" });
    await vi.waitFor(() => expect(invalidated(qc, ["break-glass-requests", "f1"])).toBe(true));
    expect(invalidated(qc, ["break-glass-outgoing", "f1", "c1"])).toBe(false);
  });

  it("a measurements event still invalidates its own key (guard)", async () => {
    const qc = mount(["measurements", "f1"], ["measurements", "f2"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    send({ resource: "measurements", family_id: "f1", origin: eventOrigin() });
    await vi.waitFor(() => expect(invalidated(qc, ["measurements", "f1"])).toBe(true));
    expect(invalidated(qc, ["measurements", "f2"])).toBe(false);
  });

  it("re-opening a dropped stream refetches open views once, never a side-effecting GET", async () => {
    vi.useFakeTimers();
    const qc = mount();
    const records = vi.fn(async () => ["r"]);
    const extract = vi.fn(async () => ({ rows: [] })); // stands in for the extraction POST
    const unsubscribe = [
      new QueryObserver(qc, { queryKey: ["records", "f1"], queryFn: records }).subscribe(() => {}),
      new QueryObserver(qc, { queryKey: ["extract", "f1", "d1"], queryFn: extract }).subscribe(() => {}),
    ];
    await vi.waitFor(() => {
      expect(streams).toHaveLength(1);
      expect(records).toHaveBeenCalledTimes(1);
      expect(extract).toHaveBeenCalledTimes(1);
    });

    streams[0].open(); // the first open is not a reconnect: nothing to resync
    await vi.advanceTimersByTimeAsync(0);
    expect(records).toHaveBeenCalledTimes(1);

    streams[0].onerror!(); // stream drops; the bridge retries after its backoff
    await vi.advanceTimersByTimeAsync(1000);
    await vi.waitFor(() => expect(streams).toHaveLength(2));
    streams[1].open();
    await vi.waitFor(() => expect(records).toHaveBeenCalledTimes(2));
    // The extraction GET re-POSTs and would wipe the user's review edits — never re-run.
    expect(extract).toHaveBeenCalledTimes(1);
    unsubscribe.forEach((u) => u());
  });

  it("a first connection that fails and later succeeds resyncs on that open", async () => {
    vi.useFakeTimers();
    const qc = mount();
    const view = openView(qc, ["records", "f1"]);
    await vi.waitFor(() => {
      expect(streams).toHaveLength(1);
      expect(view.queryFn).toHaveBeenCalledTimes(1);
    });

    streams[0].onerror!(); // never opened (e.g. the server is restarting); events are being lost
    await vi.advanceTimersByTimeAsync(1000);
    await vi.waitFor(() => expect(streams).toHaveLength(2));
    streams[1].open();
    await vi.waitFor(() => expect(view.queryFn).toHaveBeenCalledTimes(2));
    view.unsubscribe();
  });

  it("a profile refresh returning the same account and families keeps the stream: no re-open, no resync", async () => {
    // AuthProvider.refreshUser sets a NEW but identical user after every PATCH /me and on every
    // `profile` event (which each PATCH /me publishes); /me lists the families in no fixed order.
    auth.refreshUser = () => {
      auth.user = { id: "u", units: [{ id: "f2" }, { id: "f1" }] };
      rerenderBridge();
    };
    const qc = mount();
    const view = openView(qc, ["records", "f1"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    streams[0].open();
    await flush();
    expect(view.queryFn).toHaveBeenCalledTimes(1);

    send({ resource: "profile" });
    send({ resource: "profile" });
    await flush();
    await flush();
    // Re-opening would resync every open view — heavy, audited GETs — on a favourite-star click.
    expect(streams).toHaveLength(1);
    expect(streams[0].close).not.toHaveBeenCalled();
    expect(view.queryFn).toHaveBeenCalledTimes(1);
    view.unsubscribe();
  });

  it("leaving a family re-opens the stream (its families are fixed at open) and resyncs the gap", async () => {
    const qc = mount();
    const view = openView(qc, ["records", "f1"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    streams[0].open();
    await flush();
    expect(view.queryFn).toHaveBeenCalledTimes(1);

    auth.user = { id: "u", units: [{ id: "f1" }] };
    rerenderBridge();
    await vi.waitFor(() => expect(streams).toHaveLength(2));
    expect(streams[0].close).toHaveBeenCalled();
    streams[1].open();
    await vi.waitFor(() => expect(view.queryFn).toHaveBeenCalledTimes(2));
    view.unsubscribe();
  });

  it("signing out and back in does not resync the new session's first open (guard)", async () => {
    const qc = mount();
    const view = openView(qc, ["records", "f1"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    streams[0].open();

    auth.user = null;
    rerenderBridge();
    auth.user = { id: "u2", units: [{ id: "f3" }] };
    rerenderBridge();
    await vi.waitFor(() => expect(streams).toHaveLength(2));
    streams[1].open();
    await flush();
    await flush();
    expect(view.queryFn).toHaveBeenCalledTimes(1);
    view.unsubscribe();
  });

  it("StrictMode's mount → unmount → mount is not a reconnect (guard)", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <StrictMode>
        <QueryClientProvider client={qc}>
          <RealtimeBridge />
        </QueryClientProvider>
      </StrictMode>,
    );
    const view = openView(qc, ["records", "f1"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    streams[0].open();
    await flush();
    await flush();
    expect(view.queryFn).toHaveBeenCalledTimes(1);
    view.unsubscribe();
  });

  it("an event named after a side-effecting prefix never refreshes it", async () => {
    const qc = mount(["extract", "f1", "d1"], ["measurements", "f1"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    send({ resource: "extract", family_id: "f1" });
    send({ resource: "measurements", family_id: "f1", origin: eventOrigin() }); // handled after it: proves it was processed
    await vi.waitFor(() => expect(invalidated(qc, ["measurements", "f1"])).toBe(true));
    // Its GET re-runs a document extraction (a POST) and reseeds the user's review rows.
    expect(invalidated(qc, ["extract", "f1", "d1"])).toBe(false);
  });
});

// A measurement write refetched every open view twice — its own refresh, then the
// server's echo of it. The bridge routes family events through handleFamilyEvent and reports
// whether its stream is live, so an echo this tab is owed is absorbed exactly once.
describe("RealtimeBridge own-write echoes", () => {
  it("an own write's echo does not refetch an open view twice", async () => {
    const qc = mount();
    const view = openView(qc, ["measurements", "f1", "m1"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    streams[0].open();
    await flush();
    expect(view.queryFn).toHaveBeenCalledTimes(1);
    await ownWrite(qc, "f1", "measurements", async () => ({}));
    send({ resource: "measurements", family_id: "f1", origin: eventOrigin() });
    await flush();
    await flush();
    expect(view.queryFn).toHaveBeenCalledTimes(2);
    view.unsubscribe();
  });

  it("before the stream opens nothing is expected, so the event still refetches (guard)", async () => {
    const qc = mount();
    const view = openView(qc, ["measurements", "f1", "m1"]);
    await vi.waitFor(() => expect(streams).toHaveLength(1));
    await flush();
    expect(view.queryFn).toHaveBeenCalledTimes(1);
    await ownWrite(qc, "f1", "measurements", async () => ({}));
    await flush();
    send({ resource: "measurements", family_id: "f1", origin: eventOrigin() });
    await flush();
    await flush();
    expect(view.queryFn).toHaveBeenCalledTimes(3);
    view.unsubscribe();
  });

  it("a stream error forgets owed echoes: the reconnect resync and a following event both refetch", async () => {
    vi.useFakeTimers();
    const qc = mount();
    const view = openView(qc, ["measurements", "f1", "m1"]);
    await vi.waitFor(() => {
      expect(streams).toHaveLength(1);
      expect(view.queryFn).toHaveBeenCalledTimes(1);
    });
    streams[0].open();
    await ownWrite(qc, "f1", "measurements", async () => ({}));
    await vi.waitFor(() => expect(view.queryFn).toHaveBeenCalledTimes(2));

    streams[0].onerror!(); // the echo may be lost with the stream
    await vi.advanceTimersByTimeAsync(1000);
    await vi.waitFor(() => expect(streams).toHaveLength(2));
    streams[1].open();
    await vi.waitFor(() => expect(view.queryFn).toHaveBeenCalledTimes(3));
    send({ resource: "measurements", family_id: "f1", origin: eventOrigin() });
    await vi.waitFor(() => expect(view.queryFn).toHaveBeenCalledTimes(4));
    view.unsubscribe();
  });
});
