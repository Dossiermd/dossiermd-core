import { establishSession as saveTokens, browserReply } from "@/lib/browserSession.apiTestSupport";
// Regression cover for the live-update stream going dark after a network blip or a server restart.
//
// The bridge mints a 60-second ticket, opens an EventSource with it, and must heal itself: a mint
// that could not reach DossierMD, a proxy 502 while the server restarts, or a dropped stream all
// have to lead to another attempt, while a session DossierMD rejected must stop it. These run the
// REAL `mintEventStreamUrl` over a stubbed `fetch`, so they pin its contract (null = stop, a throw =
// try again) as well as the bridge's handling of it. Twins: Android `data/RealtimeClient.kt`, iOS
// `Data/RealtimeClient.swift`. Which views an event (or a reconnect) refreshes is pinned by
// RealtimeBridge.events.test.tsx, which mocks the api module this file needs real.
import { act, cleanup, render } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useCallback, useState, type ContextType } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearTokens, hasSession } from "@/lib/api";
import { resetOfflineState } from "@/lib/offlineState";
import type { Me } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { RealtimeBridge, reconnectDelayMs } from "./RealtimeBridge";

/** A DossierMD answer (JSON, as FastAPI answers everything, errors included). */
function resp(status: number, body?: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "STATUS_TEXT",
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => browserReply(body),
  } as unknown as Response;
}

/** A reverse proxy's error page while the API restarts. */
function htmlResp(status: number) {
  return {
    ok: false,
    status,
    statusText: "Bad Gateway",
    headers: new Headers({ "content-type": "text/html" }),
    json: async () => {
      throw new SyntaxError("Unexpected token '<'");
    },
  } as unknown as Response;
}

/** jsdom has no EventSource. This one records every stream and lets a test play the server. */
class FakeEventSource {
  static all: FakeEventSource[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  listeners: Record<string, ((e: { data: string }) => void)[]> = {};
  constructor(public url: string) {
    FakeEventSource.all.push(this);
  }
  addEventListener(type: string, listener: (e: { data: string }) => void) {
    (this.listeners[type] ??= []).push(listener);
  }
  /** A named server event (`event: <type>`), e.g. the restore/replay `recovery` frame. */
  emit(type: string, data: unknown) {
    for (const listener of this.listeners[type] ?? []) listener({ data: JSON.stringify(data) });
  }
  close() {
    this.closed = true;
  }
  /** The server answered 200 text/event-stream. */
  open() {
    this.onopen?.();
  }
  /** The connection dropped, or the server refused the stream. */
  fail() {
    this.onerror?.();
  }
  send(data: unknown) {
    this.onmessage?.({ data: JSON.stringify(data) });
  }
}

const latest = () => FakeEventSource.all[FakeEventSource.all.length - 1];

// What POST /events/ticket answers next, in order; once the list is empty every mint succeeds.
let mintAnswers: ((init?: RequestInit) => Response | Promise<Response>)[] = [];
let minted = 0;
const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
  if (url.endsWith("/events/ticket")) {
    const next = mintAnswers.shift();
    if (next) return next(init);
    minted++;
    return resp(200, { ticket: `ticket-${minted}` });
  }
  if (url.endsWith("/auth/refresh")) {
    return resp(200, { access_token: "tok-A2", refresh_token: "ref-A2", token_type: "bearer" });
  }
  throw new Error(`unexpected fetch ${url}`);
});
const calls = (suffix: string) =>
  fetchMock.mock.calls.filter(([url]) => String(url).endsWith(suffix)).length;
const mints = () => calls("/events/ticket");

// `units` is what the stream is subscribed to (the bridge keys the stream on it).
const USER = { id: "u1", units: [{ id: "f1" }] } as unknown as Me;

// How many times the bridge asked the provider to re-fetch /me.
let accountRefreshes = 0;

/** The provider as the app runs it: `refreshUser` swaps in a NEW `Me` object for the same person. */
function Harness({ qc }: { qc: QueryClient }) {
  const [user, setUser] = useState<Me | null>(USER);
  const refreshUser = useCallback(async () => {
    accountRefreshes++;
    setUser({ ...USER });
  }, []);
  const value = {
    user,
    loading: false,
    sessionUnverified: false,
    login: async () => null,
    completeTwofa: async () => {},
    loginWithPasskey: async () => {},
    logout: () => setUser(null),
    refreshUser,
  } as ContextType<typeof AuthContext>;
  return (
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={value}>
        <RealtimeBridge />
      </AuthContext.Provider>
    </QueryClientProvider>
  );
}

/** Let the mint's promise chain settle without moving the clock. */
const settle = () => act(() => vi.advanceTimersByTimeAsync(0));
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

/** Time passes on a healthy stream: the server's `ping` event arrives every 20 s. */
async function waitWithPings(ms: number) {
  for (let t = 0; t < ms; t += 20_000) {
    await wait(20_000);
    await act(async () => latest().emit("ping", {}));
  }
}

/** Move the clock in small steps until the next mint goes out; how long it took. */
async function untilNextMint(limitMs = 31_000): Promise<number> {
  const before = mints();
  for (let t = 100; t <= limitMs; t += 100) {
    await wait(100);
    if (mints() > before) return t;
  }
  throw new Error(`no reconnect within ${limitMs} ms`);
}

let qc: QueryClient;
let invalidate: ReturnType<typeof vi.spyOn>;

function mount() {
  return render(<Harness qc={qc} />);
}

beforeEach(async () => {
  vi.useFakeTimers();
  // The bottom of the jitter band, so every wait is exactly half its step and the ladder shows.
  vi.spyOn(Math, "random").mockReturnValue(0);
  localStorage.clear();
  resetOfflineState();
  await saveTokens({ access_token: "tok-A", refresh_token: "ref-A", token_type: "bearer" });
  FakeEventSource.all = [];
  mintAnswers = [];
  minted = 0;
  accountRefreshes = 0;
  fetchMock.mockClear();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("EventSource", FakeEventSource);
  qc = new QueryClient();
  invalidate = vi.spyOn(qc, "invalidateQueries");
});

afterEach(() => {
  cleanup();
  clearTokens();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("RealtimeBridge", () => {
  it("opens the stream with a freshly minted ticket", async () => {
    mount();
    await settle();
    expect(mints()).toBe(1);
    expect(latest().url).toMatch(/\/events\?ticket=ticket-1$/);
  });

  it("aFailedTicketMintRetriesWithBackoff", async () => {
    // No network at all: fetch rejects, request() turns it into a NetworkError. The bridge used to
    // `void open()` it — an unhandled rejection, and no stream for the rest of the session.
    const offline = () => Promise.reject(new TypeError("Failed to fetch"));
    mintAnswers = [offline, offline];
    mount();
    await settle();
    expect(mints()).toBe(1);
    expect(FakeEventSource.all).toHaveLength(0);

    const first = await untilNextMint();
    const second = await untilNextMint();
    expect(second).toBeGreaterThan(first); // the wait doubles
    await settle();
    expect(FakeEventSource.all).toHaveLength(1);
    expect(latest().url).toMatch(/ticket=ticket-1$/);
  });

  it("aMintDuringA502DoesNotKillTheStream", async () => {
    mount();
    await settle();
    latest().open();
    // The server restarts: the stream drops, and the re-mint meets the proxy's 502 page.
    mintAnswers = [() => htmlResp(502)];
    latest().fail();
    expect(latest().closed).toBe(true);
    await untilNextMint(); // the 502
    await untilNextMint(); // …is followed by another attempt, which succeeds
    await settle();
    expect(FakeEventSource.all).toHaveLength(2);
    expect(latest().closed).toBe(false);
  });

  it("a reconnect mints without forcing a token refresh first", async () => {
    // The mint goes through request(), which refreshes on a 401 itself. A forced refresh on every
    // reconnect doubled each attempt's time on a dead network and rotated a session that was fine.
    mount();
    await settle();
    latest().open();
    latest().fail();
    await untilNextMint();
    await settle();
    expect(calls("/auth/refresh")).toBe(0);
    expect(FakeEventSource.all).toHaveLength(2);
  });

  it("aRejectedSessionDoesNotRetry", async () => {
    // DossierMD itself refused the session: the access token 401s and so does the refresh.
    fetchMock.mockImplementationOnce(async () => resp(401, { detail: "expired" }));
    fetchMock.mockImplementationOnce(async () => resp(401, { detail: "invalid refresh token" }));
    mount();
    await settle();
    await wait(120_000);
    expect(mints()).toBe(1);
    expect(FakeEventSource.all).toHaveLength(0);
  });

  it("a refusal asking again cannot change stops the retries", async () => {
    // A server without this endpoint (a JSON 404) will not grow one mid-session.
    mintAnswers = [() => resp(404, { detail: "Not Found" })];
    mount();
    await settle();
    await wait(120_000);
    expect(mints()).toBe(1);
    expect(FakeEventSource.all).toHaveLength(0);
    // …not even when the browser comes back online or the tab is shown again.
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await settle();
    expect(mints()).toBe(1);
  });

  it("the demo account's read-only 403 stops the stream for the whole visit", async () => {
    // The public demo is signed in but may not POST (app/deps.py denies every demo write), so its
    // ticket mint is a JSON 403: the mint returns null and the session stays. Each return to the
    // tab used to POST /events/ticket again — a fresh 403 from every demo visitor on every focus.
    mintAnswers = [() => resp(403, { detail: "the demo account is read-only" })];
    mount();
    await settle();
    expect(mints()).toBe(1);
    for (let i = 0; i < 3; i++) {
      await act(async () => {
        document.dispatchEvent(new Event("visibilitychange"));
        window.dispatchEvent(new Event("online"));
      });
      await settle();
    }
    await wait(120_000);
    expect(mints()).toBe(1);
    expect(FakeEventSource.all).toHaveLength(0);
  });

  it("a rate-limited mint (429) is retried", async () => {
    mintAnswers = [() => resp(429, { detail: "Too many requests" })];
    mount();
    await settle();
    await untilNextMint();
    await settle();
    expect(FakeEventSource.all).toHaveLength(1);
  });

  it("aReconnectInvalidatesTheCache", async () => {
    mount();
    await settle();
    latest().open();
    expect(invalidate).not.toHaveBeenCalled(); // the first open: nothing was missed

    latest().fail();
    await untilNextMint();
    await settle();
    latest().open();
    // Events published while the stream was down never arrived: refetch everything, once —
    // everything but the side-effecting reads (lib/realtime.ts resyncAll; the event-routing suite
    // in RealtimeBridge.events.test.tsx pins which).
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(invalidate).toHaveBeenCalledWith({ predicate: expect.any(Function) });
  });

  it("a reconnect after a gap also re-fetches the account", async () => {
    // /me is not a React Query entry — AuthProvider holds it — so invalidating the cache cannot
    // replay a `profile` event missed while the stream was down: a timezone, unit or hidden-page
    // change made on the phone meanwhile stayed stale in this tab until a reload.
    mount();
    await settle();
    await act(async () => latest().open());
    expect(accountRefreshes).toBe(0); // the first open: nothing was missed

    latest().fail();
    await untilNextMint();
    await settle();
    await act(async () => latest().open());
    await settle();
    expect(accountRefreshes).toBe(1);
    // …and the new Me it hands back does not reopen the stream.
    expect(FakeEventSource.all).toHaveLength(2);
    expect(latest().closed).toBe(false);
  });

  it("a stream that drops as soon as it opens keeps backing off", async () => {
    // Before, every onopen reset the wait to 1 s — a server that accepts and hangs up at once was
    // re-dialled every second, and each reconnect now refetches every open view.
    mount();
    await settle();
    latest().open();
    latest().fail();
    const first = await untilNextMint();
    await settle();
    latest().open();
    latest().fail();
    const second = await untilNextMint();
    expect(second).toBeGreaterThan(first);
  });

  it("a stream that stayed up a full liveness window starts the ladder again", async () => {
    mount();
    await settle();
    latest().open();
    latest().fail();
    const first = await untilNextMint();
    await settle();
    latest().open();
    await waitWithPings(60_000);
    latest().fail();
    expect(await untilNextMint()).toBe(first);
  });

  it("a stream that falls silent is reopened and every view refetched once", async () => {
    // A half-open connection raises no error: without the timer this tab stays stale for good.
    mount();
    await settle();
    await act(async () => latest().open());
    const dead = latest();
    await waitWithPings(20_000);
    await wait(59_000);
    expect(dead.closed).toBe(false);
    await wait(1_000);
    expect(dead.closed).toBe(true);
    await untilNextMint();
    await settle();
    expect(FakeEventSource.all).toHaveLength(2);
    expect(invalidate).not.toHaveBeenCalled(); // only once a stream is up again
    await act(async () => latest().open());
    expect(invalidate).toHaveBeenCalledTimes(1);
    await waitWithPings(120_000);
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(accountRefreshes).toBe(1);
    expect(mints()).toBe(2);
  });

  it("streams that open but never deliver back off and refetch only once one delivers", async () => {
    // A proxy that buffers the stream: without this, every tab would reload every view each minute.
    mount();
    const waits: number[] = [];
    for (let i = 0; i < 4; i++) {
      await settle();
      await act(async () => latest().open());
      await wait(60_000);
      expect(latest().closed).toBe(true);
      waits.push(await untilNextMint());
    }
    expect(waits).toEqual([...waits].sort((a, b) => a - b));
    expect(waits[3]).toBeGreaterThan(waits[0]);
    expect(invalidate).not.toHaveBeenCalled();
    expect(accountRefreshes).toBe(0);
    await settle();
    await act(async () => latest().open());
    await waitWithPings(60_000);
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(accountRefreshes).toBe(1);
  });

  it("the server's pings keep a quiet stream open without refetching anything", async () => {
    mount();
    await settle();
    await act(async () => latest().open());
    await waitWithPings(600_000);
    expect(latest().closed).toBe(false);
    expect(mints()).toBe(1);
    expect(invalidate).not.toHaveBeenCalled();
    expect(accountRefreshes).toBe(0);
  });

  it("a connection that never answers is given up and backs off", async () => {
    mount();
    await settle();
    await wait(60_000);
    expect(FakeEventSource.all[0].closed).toBe(true);
    const first = await untilNextMint();
    await settle();
    await wait(60_000);
    expect(FakeEventSource.all[1].closed).toBe(true);
    expect(await untilNextMint()).toBeGreaterThan(first);
  });

  it("a silent stream does not reconnect once the session has ended", async () => {
    mount();
    await settle();
    await act(async () => latest().open());
    await wait(30_000);
    await act(async () => clearTokens());
    expect(latest().closed).toBe(true);
    const before = fetchMock.mock.calls.length;
    await wait(300_000);
    expect(fetchMock.mock.calls.length).toBe(before); // no ticket, no token refresh
    expect(FakeEventSource.all).toHaveLength(1);
  });

  it("theBrowserComingBackOnlineReconnectsAtOnce", async () => {
    mount();
    await settle();
    latest().open();
    mintAnswers = [() => Promise.reject(new TypeError("Failed to fetch"))];
    latest().fail();
    // Offline: this one fails, and the next attempt is due 1 s later (the bottom of the 2 s
    // step's jitter band).
    await untilNextMint();
    await wait(100);
    const before = mints();
    await act(async () => {
      window.dispatchEvent(new Event("online"));
    });
    await settle();
    expect(mints()).toBe(before + 1);
    expect(FakeEventSource.all).toHaveLength(2);

    // The pending retry was consumed, not left to fire later. With the reopened stream up, a
    // stale timer would be caught by open()'s own `es` guard and prove nothing, so drop the new
    // stream: its reconnect waits out the next step (2 s), and nothing may go out before that.
    latest().fail();
    await wait(1_000); // past the consumed retry's original deadline
    expect(mints()).toBe(before + 1);
    await wait(1_000); // the new backoff step
    expect(mints()).toBe(before + 2);
  });

  it("a tab becoming visible reconnects only when there is no stream", async () => {
    let state: DocumentVisibilityState = "visible";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
    try {
      mount();
      await settle();
      latest().open();
      // A live stream: showing the tab changes nothing.
      await act(async () => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await settle();
      expect(mints()).toBe(1);

      mintAnswers = [() => Promise.reject(new TypeError("Failed to fetch"))];
      latest().fail();
      await untilNextMint();
      state = "hidden";
      await act(async () => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      expect(mints()).toBe(2); // hidden: no attempt
      state = "visible";
      await act(async () => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await settle();
      expect(mints()).toBe(3);
      expect(FakeEventSource.all).toHaveLength(2);
    } finally {
      delete (document as unknown as Record<string, unknown>).visibilityState;
    }
  });

  it("unmountCancelsThePendingReconnect", async () => {
    const view = mount();
    await settle();
    latest().open();
    latest().fail();
    view.unmount();
    await wait(120_000);
    await act(async () => {
      window.dispatchEvent(new Event("online"));
    });
    await settle();
    expect(mints()).toBe(1);
    expect(FakeEventSource.all).toHaveLength(1);
  });

  // A page the browser keeps in its back/forward cache is evicted when a response reaches it, so
  // leaving the page must leave nothing open, waiting or in flight — a reconnect ladder against a
  // refusing server used to keep minting right up to (and through) the navigation away.
  const pageTransition = (type: "pagehide" | "pageshow", persisted: boolean) =>
    act(async () => {
      window.dispatchEvent(new PageTransitionEvent(type, { persisted }));
    });

  it("leaving the page aborts a mint in flight and nothing reconnects until it is restored", async () => {
    let mintSignal: AbortSignal | null | undefined;
    mintAnswers = [
      (init) =>
        new Promise<Response>((_resolve, reject) => {
          mintSignal = init?.signal;
          init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        }),
    ];
    mount();
    await settle();
    expect(mints()).toBe(1);
    expect(mintSignal?.aborted).toBe(false);

    await pageTransition("pagehide", true);
    expect(mintSignal?.aborted).toBe(true);
    await wait(120_000);
    await act(async () => {
      window.dispatchEvent(new Event("online"));
    });
    await settle();
    expect(mints()).toBe(1);
    expect(FakeEventSource.all).toHaveLength(0);

    // Restored from the back/forward cache: one fresh mint, and the stream opens.
    await pageTransition("pageshow", true);
    await settle();
    expect(mints()).toBe(2);
    expect(FakeEventSource.all).toHaveLength(1);
  });

  it("leaving the page closes the stream and cancels the waiting reconnect; a restore resyncs", async () => {
    mount();
    await settle();
    latest().open();
    latest().fail(); // a reconnect is now waiting (the stream was refused)
    await pageTransition("pagehide", true);
    await wait(120_000);
    expect(mints()).toBe(1);

    // A page shown fresh (not from the cache) is a new document: this one stays suspended.
    await pageTransition("pageshow", false);
    await settle();
    expect(mints()).toBe(1);

    await pageTransition("pageshow", true);
    await settle();
    expect(mints()).toBe(2);
    latest().open();
    // Whatever was published while the page was away never arrived: everything refetches once.
    expect(invalidate).toHaveBeenCalledTimes(1);
  });

  it("leaving the page with a live stream closes it", async () => {
    mount();
    await settle();
    latest().open();
    const live = latest();
    await pageTransition("pagehide", true);
    expect(live.closed).toBe(true);
    await wait(120_000);
    expect(mints()).toBe(1);
  });

  it("a mint that answers after unmount opens nothing and schedules nothing", async () => {
    let answer!: (r: Response) => void;
    mintAnswers = [() => new Promise<Response>((r) => (answer = r))];
    const view = mount();
    await settle();
    view.unmount();
    answer(htmlResp(502));
    await wait(120_000);
    expect(mints()).toBe(1);
    expect(FakeEventSource.all).toHaveLength(0);
  });

  // The server's one-use ticket is an opaque 43-character base64url string, sent as
  // `?ticket=` (never `?token=`). The bridge never decodes it, carries its exact bytes into the
  // URL, mints a new one per connection and stores none. Twins: Android RealtimeRecoveryTest,
  // iOS RealtimeClientTests.
  const OPAQUE_1 = "Ab-_" + "A".repeat(38) + "w";
  const OPAQUE_2 = "_".repeat(42) + "8";
  const params = (url: string) => new URL(url, "https://health.example.org").searchParams;
  const queryValue = (url: string) => params(url).get("ticket");

  it("treats each opaque ticket as exact bytes and mints a fresh one per connection", async () => {
    mintAnswers = [() => resp(200, { ticket: OPAQUE_1 }), () => resp(200, { ticket: OPAQUE_2 })];
    mount();
    await settle();
    const first = latest();
    expect([...params(first.url).keys()]).toEqual(["ticket"]);
    expect(queryValue(first.url) === OPAQUE_1).toBe(true);
    first.open();
    first.fail();
    expect(first.closed).toBe(true);
    await untilNextMint();
    await settle();
    expect(mints()).toBe(2);
    expect(queryValue(latest().url) === OPAQUE_2).toBe(true);
    expect(latest().url === first.url).toBe(false);
    const stored = [
      ...Object.keys(localStorage).map((k) => `${k}=${localStorage.getItem(k)}`),
      ...Object.keys(sessionStorage).map((k) => `${k}=${sessionStorage.getItem(k)}`),
    ].join("\n");
    expect(stored.includes(OPAQUE_1) || stored.includes(OPAQUE_2)).toBe(false);
  });

  it("a refused admission (EventSource error) mints again and never touches the session", async () => {
    // The server answers a spent, expired or otherwise refused ticket with a fixed 401 on GET;
    // EventSource only sees an error. That is a stream failure, never a sign-out.
    mount();
    await settle();
    for (let n = 1; n <= 3; n++) {
      latest().fail();
      expect(latest().closed).toBe(true);
      await untilNextMint();
      await settle();
      expect(mints()).toBe(n + 1);
    }
    expect(hasSession()).toBe(true);
    expect(calls("/auth/refresh")).toBe(0);
    expect(FakeEventSource.all).toHaveLength(4);
  });

  it("proxy HTML 401/403 and JSON 503 on the mint are retried, keeping the session", async () => {
    mintAnswers = [() => htmlResp(401), () => htmlResp(403), () => resp(503, { detail: { code: "realtime_unavailable" } })];
    mount();
    await settle();
    await untilNextMint();
    await untilNextMint();
    await untilNextMint();
    await settle();
    expect(FakeEventSource.all).toHaveLength(1);
    expect(hasSession()).toBe(true);
  });

  it("an opaque ticket that lands after unmount opens nothing", async () => {
    let answer!: (r: Response) => void;
    mintAnswers = [() => new Promise<Response>((r) => (answer = r))];
    const view = mount();
    await settle();
    view.unmount();
    answer(resp(200, { ticket: OPAQUE_1 }));
    await wait(120_000);
    expect(mints()).toBe(1);
    expect(FakeEventSource.all).toHaveLength(0);
  });

  it("a profile event refreshes the account without reopening the stream", async () => {
    mount();
    await settle();
    latest().open();
    await act(async () => {
      latest().send({ resource: "profile" });
    });
    await settle();
    // refreshUser hands the provider a new Me for the same person. Keyed on the object, the effect
    // tore the stream down and re-minted — dropping whatever was published in between.
    expect(FakeEventSource.all).toHaveLength(1);
    expect(latest().closed).toBe(false);
    expect(mints()).toBe(1);
  });
});

/** DossierMD's exact restore/replay refusal of the ticket mint. */
function recoveryResp(status: number, code: string, retryAfter?: string) {
  return {
    ok: false,
    status,
    statusText: "STATUS_TEXT",
    headers: new Headers({
      "content-type": "application/json",
      ...(retryAfter ? { "retry-after": retryAfter } : {}),
    }),
    json: async () => browserReply({ detail: { code, message: "fixed" } }),
  } as unknown as Response;
}

describe("RealtimeBridge restore/replay recovery", () => {
  it.each([
    ["restore_replay_pending", 7, 7_000],
    ["restore_gate_busy", 7, 7_000],
    ["restore_replay_pending", undefined, 5_000],
    ["restore_gate_busy", undefined, 1_000],
  ])(
    "recoveryStreamClosesAndReconnectsAfterRetryFloor (%s, %s s)",
    async (code, retryAfter, floorMs) => {
      mount();
      await settle();
      latest().open();
      const refreshesBefore = accountRefreshes;
      invalidate.mockClear();
      await act(async () => {
        latest().emit("recovery", { code, ...(retryAfter ? { retry_after_seconds: retryAfter } : {}) });
      });
      expect(latest().closed).toBe(true);
      // An early wake (back online, tab shown) cannot jump the server's floor.
      await act(async () => {
        window.dispatchEvent(new Event("online"));
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await wait(floorMs - 100);
      expect(mints()).toBe(1);
      await wait(200);
      expect(mints()).toBe(2); // exactly one reconnect, at the floor
      await wait(50_000); // that attempt has not opened yet, and is still within its minute
      expect(mints()).toBe(2);
      // The refusal itself never signs out, refetches the account or resyncs views.
      expect(accountRefreshes).toBe(refreshesBefore);
      expect(invalidate).not.toHaveBeenCalled();
      expect(calls("/auth/refresh")).toBe(0);
    },
  );

  it("an unknown frame code is ignored and the stream stays open", async () => {
    mount();
    await settle();
    latest().open();
    await act(async () => {
      latest().emit("recovery", { code: "something_else", retry_after_seconds: 3 });
    });
    await waitWithPings(80_000);
    expect(latest().closed).toBe(false);
    expect(mints()).toBe(1);
  });

  it.each([
    [503, "restore_replay_pending", "7", 7_000],
    [503, "restore_gate_busy", "7", 7_000],
    [503, "restore_replay_pending", undefined, 5_000],
    [503, "restore_gate_busy", undefined, 1_000],
  ])(
    "a %s %s ticket refusal keeps the session and waits for the floor",
    async (status, code, retryAfter, floorMs) => {
      mintAnswers = [() => recoveryResp(status, code, retryAfter)];
      mount();
      await settle();
      expect(mints()).toBe(1);
      expect(FakeEventSource.all).toHaveLength(0);
      await wait(floorMs - 100);
      expect(mints()).toBe(1);
      await wait(200);
      expect(mints()).toBe(2);
      await settle();
      expect(FakeEventSource.all).toHaveLength(1);
      expect(calls("/auth/refresh")).toBe(0);
    },
  );

  it("another 409 code still stops the stream (no recovery reading of every conflict)", async () => {
    mintAnswers = [() => resp(409, { detail: { code: "private_source" } })];
    mount();
    await settle();
    await wait(120_000);
    expect(mints()).toBe(1);
  });

  it("unmounting during the floor cancels the reconnect", async () => {
    const view = mount();
    await settle();
    latest().open();
    await act(async () => {
      latest().emit("recovery", { code: "restore_replay_pending", retry_after_seconds: 5 });
    });
    view.unmount();
    await wait(60_000);
    expect(mints()).toBe(1);
  });
});

describe("reconnectDelayMs", () => {
  it("doubles from 1 s to a 30 s cap, jittered across the upper half of each step", async () => {
    const low = () => 0;
    const high = () => 1;
    expect([0, 1, 2, 3, 4, 5, 6, 20].map((n) => reconnectDelayMs(n, high))).toEqual([
      1_000, 2_000, 4_000, 8_000, 16_000, 30_000, 30_000, 30_000,
    ]);
    expect(reconnectDelayMs(0, low)).toBe(500);
    expect(reconnectDelayMs(20, low)).toBe(15_000);
  });
});
