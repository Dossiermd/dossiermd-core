import { establishSession as saveTokens, storedSession, browserReply, createSiblingSession } from "@/lib/browserSession.apiTestSupport";
// Regression cover for the "app signs you out / hangs when the server can't be reached" bug.
//
// The rule, shared with the mobile clients (android data/offline/OfflinePolicy.kt, ios
// Data/Offline/OfflinePolicy.swift): ONLY an explicit 401/403 from the server may end a session.
// A transport failure — no network, DNS, a timeout, a 5xx, a captive portal — means "we couldn't
// ask", and clearing the session there strands a user who cannot sign back in without a network.
//
// The story harness (vitest.setup.ts) globally vi.mock()s "@/lib/api"; undo that so these
// exercise the real request().
import type { CapabilityHandle } from "@/bootstrap/capability";
import { vi } from "vitest";
vi.unmock("@/lib/api");
// markOnline wrapped in a spy (still the real one): whether the API layer ever CLAIMED to be online
// is the flap, and the final banner state alone can't show a false→true round trip.
vi.mock("@/lib/offlineState", async (importOriginal) => {
  const real = await importOriginal<typeof import("@/lib/offlineState")>();
  return { ...real, markOnline: vi.fn(real.markOnline) };
});

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { renderHook } from "@testing-library/react";
import {
  ApiError,
  LOCAL_PHI_CLEARED_EVENT,
  LONG_REQUEST_TIMEOUT_MS,
  NetworkError,
  REQUEST_TIMEOUT_MS,
  SESSION_ENDED_EVENT,
  WORKOUT_DRAFT_KEY,
  api,
  assistantChatStream,
  clearTokens,
  hasSession,
  isSessionRejected,
  isUnreachable,
  mintEventStreamUrl,
  refreshSession,
} from "@/lib/api";
import { markOffline, markOnline, resetOfflineState, useOffline } from "@/lib/offlineState";
import { readFailure } from "@/lib/readFailure";

/** A DossierMD answer. Our API (FastAPI) answers every call — errors included — as JSON, and
 *  the content type is what tells it apart from an appliance in front of it, so the default
 *  has to say so or every stubbed 401/403/5xx below would read as a proxy's. */
function resp(status: number, body?: unknown, contentType = "application/json") {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "STATUS_TEXT",
    headers: new Headers({ "content-type": contentType }),
    json: async () => browserReply(body),
  } as unknown as Response;
}

/** A captive portal, a WAF block page, a Cloudflare 52x or a reverse-proxy auth gate. */
function htmlResp(status: number) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "STATUS_TEXT",
    headers: new Headers({ "content-type": "text/html; charset=utf-8" }),
    json: async () => {
      throw new SyntaxError("Unexpected token '<', \"<!DOCTYPE \"... is not valid JSON");
    },
  } as unknown as Response;
}

/** A load balancer's bare status line: no content type, no body. */
function emptyResp(status: number) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "STATUS_TEXT",
    headers: new Headers(),
    json: async () => {
      throw new SyntaxError("Unexpected end of JSON input");
    },
  } as unknown as Response;
}

const TOKENS_B = { access_token: "tok-B", refresh_token: "ref-B", token_type: "bearer" };

/** A promise the test settles by hand — for a refresh that is still on the wire. */
function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

function storedTokens() {
  return storedSession() as { access_token: string } | null;
}

function offlineNow() {
  return renderHook(() => useOffline()).result.current;
}

const fetchMock = vi.fn();

beforeEach(async () => {
  localStorage.clear();
  resetOfflineState();
  await saveTokens({ access_token: "tok-A", refresh_token: "ref-A", token_type: "bearer" });
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("isSessionRejected", () => {
  it.each([undefined, "same-origin", "include"])("uses cookie credentials %s only for issuer and email-confirmation requests", async (setting) => {
    vi.stubEnv("VITE_BROWSER_CREDENTIALS", setting);
    try {
      fetchMock.mockResolvedValue(resp(200, {}));
      await api.me();
      const resource = fetchMock.mock.calls[0][1];
      expect(resource.headers.authorization).toBe("Bearer tok-A");
      // same-origin excludes ambient cookies when the deployment's API is on
      // another origin, even though cookie operations explicitly opt into include.
      expect(new Request("https://api.example.com/api/auth/me", resource).credentials).toBe("same-origin");
      await api.verifyEmailLink("email-claim" as CapabilityHandle);
      fetchMock.mockResolvedValue(resp(200, TOKENS_B));
      await api.opaqueLoginFinish({ ceremony_id: "ceremony", ke3: "proof" });
      expect(fetchMock.mock.calls.slice(1).every(([, init]) => init.credentials === (setting ?? "same-origin"))).toBe(true);
    } finally { vi.unstubAllEnvs(); }
  });
  it("fences a rejected response body that finishes after a different user signs in", async () => {
    const body = deferred<unknown>(); const reading = deferred<void>();
    fetchMock.mockResolvedValue({ ...resp(409), json: () => { reading.resolve(); return body.promise; } });
    const request = api.me().catch((e: unknown) => e);
    await reading.promise;
    clearTokens();
    await saveTokens({ access_token: "tok-C" });
    body.resolve({ detail: { message: "Previous account conflict", entry_id: "old-entry" } });
    const error = await request;
    expect(error).toBeInstanceOf(NetworkError);
    expect(error).not.toBeInstanceOf(ApiError);
    expect(storedTokens()?.access_token).toBe("tok-C");
  });
  it("fences a terminal rejection before reading its body when sign-in starts during teardown", async () => {
    const readBody = vi.fn(async () => ({ detail: "Previous account rejected" }));
    fetchMock.mockResolvedValueOnce({ ...resp(401), json: readBody })
      .mockResolvedValueOnce(resp(401, { detail: { code: "revoked" } }));
    let signin: Promise<void> | undefined;
    const onEnded = () => queueMicrotask(() => { signin = saveTokens({ access_token: "tok-C" }); });
    window.addEventListener(SESSION_ENDED_EVENT, onEnded, { once: true });
    try {
      const error = await api.me().catch((e: unknown) => e);
      await signin;
      expect(error).toBeInstanceOf(NetworkError);
      expect(isSessionRejected(error)).toBe(false);
      expect(readBody).not.toHaveBeenCalled();
      expect(storedTokens()?.access_token).toBe("tok-C");
    } finally { window.removeEventListener(SESSION_ENDED_EVENT, onEnded); }
  });
  it("fences a terminal rejection body if another patient signs in while it is read", async () => {
    const body = deferred<unknown>(); const reading = deferred<void>();
    fetchMock.mockResolvedValueOnce({ ...resp(401), json: () => { reading.resolve(); return body.promise; } })
      .mockResolvedValueOnce(resp(401, { detail: { code: "revoked" } }));
    const request = api.me().catch((e: unknown) => e);
    expect(await Promise.race([reading.promise.then(() => true), request.then(() => false)])).toBe(true);
    await saveTokens({ access_token: "tok-C" });
    body.resolve({ detail: "Previous account rejected" });
    const error = await request;
    expect(error).toBeInstanceOf(NetworkError);
    expect(isSessionRejected(error)).toBe(false);
    expect(storedTokens()?.access_token).toBe("tok-C");
  });
  it("is true only for an explicit 401/403 from the server", async () => {
    expect(isSessionRejected(new ApiError(401, "nope", undefined, true))).toBe(true);
    expect(isSessionRejected(new ApiError(403, "nope", undefined, true))).toBe(true);
  });

  it("is false for anything that is not an answer from DossierMD", async () => {
    // The hospital case: no network, or a socket that opens and never replies.
    expect(isSessionRejected(new NetworkError())).toBe(false);
    expect(isSessionRejected(new TypeError("Failed to fetch"))).toBe(false);
    expect(isSessionRejected(new DOMException("timed out", "TimeoutError"))).toBe(false);
  });

  it("is false for server errors and other client errors", async () => {
    for (const status of [400, 404, 409, 422, 429, 500, 502, 503, 504, 511]) {
      expect(isSessionRejected(new ApiError(status, "x"))).toBe(false);
    }
  });
});

describe("request() when the server can't be reached", () => {
  it("raises NetworkError and KEEPS the stored session", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    await expect(api.me()).rejects.toBeInstanceOf(NetworkError);
    expect(hasSession()).toBe(true);
  });

  it("passes an abort signal so a request can't hang forever", async () => {
    fetchMock.mockResolvedValue(resp(200, { id: "u1" }));
    await api.me();
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(init.signal).toBeInstanceOf(AbortSignal);
  });

  it("has a request deadline short enough to be a UI budget", async () => {
    // Deliberately 30 s, not the mobile READ 20 s: web has no vault to fall back to, so there
    // is no inner/outer split.
    expect(REQUEST_TIMEOUT_MS).toBe(30_000);
  });

  it("does NOT clear tokens when the 401-refresh can't reach the server", async () => {
    // The routine bad-reception case: the access token expired, we got a 401, and then the
    // network dropped before the refresh could be answered. The refresh token is probably fine.
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" })) // GET /me
      .mockRejectedValueOnce(new TypeError("Failed to fetch")); // POST /auth/refresh
    await expect(api.me()).rejects.toBeInstanceOf(NetworkError);
    expect(hasSession()).toBe(true);
  });

  it("does NOT clear tokens when the refresh gets a 5xx from a proxy", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" })) // GET /me
      .mockResolvedValueOnce(resp(502, {})); // POST /auth/refresh — a gateway, not our server
    await expect(api.me()).rejects.toBeInstanceOf(NetworkError);
    expect(hasSession()).toBe(true);
  });

  it("DOES clear tokens when the server rejects the refresh token", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" })) // GET /me
      .mockResolvedValueOnce(resp(401, { detail: "invalid refresh token" })) // refresh rejected
      .mockResolvedValueOnce(resp(401, { detail: "expired" })); // retry, still 401
    await expect(api.me()).rejects.toBeInstanceOf(ApiError);
    expect(hasSession()).toBe(false);
  });
});

// Only DossierMD
// ITSELF may end a session, and our API always answers as JSON: a captive portal's HTML 403, a
// reverse-proxy auth gate's 401 and a load balancer's bare 502 are "couldn't ask", not "no".
describe("an answer that did not come from DossierMD", () => {
  it("anHtml403OnRefreshDoesNotEndTheSession", async () => {
    localStorage.setItem(WORKOUT_DRAFT_KEY, '{"exercises":[]}');
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" })) // GET /me
      .mockResolvedValueOnce(htmlResp(403)); // POST /auth/refresh — the hotel wifi's sign-in page
    await expect(api.me()).rejects.toBeInstanceOf(NetworkError);
    expect(hasSession()).toBe(true);
    // The draft is the evidence: clearTokens() would have wiped it with the session.
    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).not.toBeNull();
  });

  it("anHtml401FromAProxyDoesNotRefreshOrWipe", async () => {
    const cleared = vi.fn();
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, cleared);
    try {
      fetchMock.mockResolvedValueOnce(htmlResp(401));
      await expect(api.me()).rejects.toBeInstanceOf(NetworkError);
      expect(fetchMock).toHaveBeenCalledTimes(1); // no refresh POST
      expect(cleared).not.toHaveBeenCalled();
      expect(hasSession()).toBe(true);
    } finally {
      window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, cleared);
    }
  });

  it("anHtml403OnMeIsNotARejection", async () => {
    fetchMock.mockResolvedValueOnce(htmlResp(403));
    const err = await api.me().catch((e: unknown) => e);
    expect(err).toBeInstanceOf(NetworkError);
    expect(isSessionRejected(err)).toBe(false);
    expect(isUnreachable(err)).toBe(true);
  });

  it("aProxy502WithNoBodyRaisesTheBannerAndIsANetworkError", async () => {
    fetchMock.mockResolvedValueOnce(emptyResp(502));
    await expect(api.listRecords("fam")).rejects.toBeInstanceOf(NetworkError);
    expect(offlineNow()).toBe(true);
    expect(hasSession()).toBe(true);
  });

  it("aCloudflare52xHtmlIsUnreachable", async () => {
    fetchMock.mockResolvedValueOnce(htmlResp(522));
    await expect(api.listRecords("fam")).rejects.toThrow("DossierMD isn't responding right now");
    expect(offlineNow()).toBe(true);
  });

  it("aCaptivePortal200IsANetworkErrorNotASyntaxError", async () => {
    fetchMock.mockResolvedValueOnce(htmlResp(200));
    await expect(api.listRecords("fam")).rejects.toBeInstanceOf(NetworkError);
    expect(offlineNow()).toBe(true);
  });

  // The portal's 200 used to mark the app online on its status, then offline again once the page
  // failed to parse. The banner's recovery refetches every errored query on that "online", each
  // one met the same page, and the round trip repeated for as long as the portal answered.
  it("aCaptivePortal200WhileOfflineNeverReadsAsOnline", async () => {
    markOffline();
    vi.mocked(markOnline).mockClear();
    fetchMock.mockResolvedValueOnce(htmlResp(200));
    await expect(api.listRecords("fam")).rejects.toBeInstanceOf(NetworkError);
    expect(markOnline).not.toHaveBeenCalled();
    expect(offlineNow()).toBe(true);
  });

  it("a real answer after an outage still clears the banner", async () => {
    markOffline();
    fetchMock.mockResolvedValueOnce(resp(200, []));
    await expect(api.listRecords("fam")).resolves.toEqual([]);
    expect(offlineNow()).toBe(false);
  });

  it("aRefreshAnsweredWithHtmlKeepsTheSession", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" })) // GET /me
      .mockResolvedValueOnce(htmlResp(200)); // POST /auth/refresh — a portal's 200 page
    await expect(api.me()).rejects.toBeInstanceOf(NetworkError);
    expect(hasSession()).toBe(true);
  });

  // Deliberate divergence from Android's isUnreachable (`code >= 500`): the backend's JSON 503s
  // are answers the web branches on (voice not configured, malware scanner down, …).
  it("aJson503FromDossierMDIsStillAnApiError", async () => {
    fetchMock.mockResolvedValueOnce(resp(503, { detail: "transcription not configured" }));
    const err = await api.listRecords("fam").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(503);
    expect(isUnreachable(err)).toBe(false);
    expect(offlineNow()).toBe(false);
  });

  it("a422IsStillAnApiError", async () => {
    fetchMock.mockResolvedValueOnce(resp(422, { detail: "bad value" }));
    await expect(api.listRecords("fam")).rejects.toMatchObject({ status: 422, message: "bad value" });
    expect(offlineNow()).toBe(false);
  });
});

// Every call in flight 401s at once when the access token expires.
describe("the token refresh", () => {
  const flush = () => new Promise((r) => setTimeout(r, 0));
  const refreshCalls = () =>
    fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/auth/refresh")).length;

  it("concurrentUnauthorizedCallsIssueOneRefresh", async () => {
    const refreshAnswer = deferred<Response>();
    let meCalls = 0;
    fetchMock.mockImplementation((url: string) => {
      if (url.endsWith("/auth/refresh")) return refreshAnswer.promise;
      meCalls += 1;
      return Promise.resolve(meCalls <= 2 ? resp(401, { detail: "expired" }) : resp(200, { id: "u1" }));
    });
    const a = api.me();
    const b = api.me();
    await flush(); // both 401s are in and waiting on the refresh
    refreshAnswer.resolve(resp(200, TOKENS_B));
    await expect(a).resolves.toEqual({ id: "u1" });
    await expect(b).resolves.toEqual({ id: "u1" });
    expect(refreshCalls()).toBe(1);
  });

  it("aRefreshThatLandsAfterSignOutDoesNotResurrectTheSession", async () => {
    const refreshAnswer = deferred<Response>();
    let meCalls = 0;
    fetchMock.mockImplementation((url: string) => {
      if (url.endsWith("/auth/refresh")) return refreshAnswer.promise;
      meCalls += 1;
      return Promise.resolve(meCalls === 1 ? resp(401, { detail: "expired" }) : resp(200, { id: "u1" }));
    });
    const call = api.me().catch((e: unknown) => e);
    await flush();
    clearTokens(); // the user signs out while the refresh is on the wire
    refreshAnswer.resolve(resp(200, TOKENS_B));
    await call;
    expect(hasSession()).toBe(false);
  });

  it("aRefreshForAReplacedSessionDoesNotOverwriteIt", async () => {
    const refreshAnswer = deferred<Response>();
    fetchMock.mockImplementation((url: string) =>
      url.endsWith("/auth/refresh") ? refreshAnswer.promise : Promise.resolve(resp(401, { detail: "expired" })),
    );
    const call = api.me().catch((e: unknown) => e);
    await flush();
    // Someone signs in on this browser while the old session's refresh is still on the wire.
    await saveTokens({ access_token: "tok-C", refresh_token: "ref-C", token_type: "bearer" });
    refreshAnswer.resolve(resp(200, TOKENS_B));
    const err = await call;
    expect(storedTokens()?.access_token).toBe("tok-C");
    // …and the stale call must not read as a verdict on the NEW session either.
    expect(isSessionRejected(err)).toBe(false);
  });

  it("a rejection for a replaced session is not a verdict on the new one", async () => {
    const refreshAnswer = deferred<Response>();
    fetchMock.mockImplementation((url: string) =>
      url.endsWith("/auth/refresh") ? refreshAnswer.promise : Promise.resolve(resp(401, { detail: "expired" })),
    );
    const call = api.me().catch((e: unknown) => e);
    await flush();
    await saveTokens({ access_token: "tok-C", refresh_token: "ref-C", token_type: "bearer" });
    refreshAnswer.resolve(resp(401, { detail: "invalid refresh token" })); // the OLD token, rejected
    const err = await call;
    expect(storedTokens()?.access_token).toBe("tok-C");
    // AuthProvider clears the session on an isSessionRejected error: that would sign C out.
    expect(isSessionRejected(err)).toBe(false);
  });

  // Tabs share localStorage, and every refresh mints a new refresh token. So another tab of the
  // SAME session refreshing first looks, from here, exactly like the stored token changing under
  // us. That is not a new sign-in: its pair is as valid as ours would be.
  it("legacyStorageWritesCannotReplaceTheInMemoryOwner", async () => {
    const refreshAnswer = deferred<Response>();
    let meCalls = 0;
    fetchMock.mockImplementation((url: string) => {
      if (url.endsWith("/auth/refresh")) return refreshAnswer.promise;
      meCalls += 1;
      return Promise.resolve(meCalls === 1 ? resp(401, { detail: "expired" }) : resp(200, { id: "u1" }));
    });
    const call = api.me();
    await flush();
    // The other tab writes the shared storage directly; this tab's code never sees a saveTokens.
    localStorage.setItem(
      "mm-tokens",
      JSON.stringify({ access_token: "tok-A2", refresh_token: "ref-A2", token_type: "bearer" }),
    );
    refreshAnswer.resolve(resp(200, TOKENS_B));
    await expect(call).resolves.toEqual({ id: "u1" });
    const resent = fetchMock.mock.calls[fetchMock.mock.calls.length - 1][1] as RequestInit;
    expect((resent.headers as Record<string, string>).authorization).toBe("Bearer tok-B");
    expect(storedTokens()?.access_token).toBe("tok-B");
  });

  // Android TokenAuthenticator: a call whose token a sibling already refreshed re-sends with the
  // current one. Refreshing again from here was a second POST for a session that was fine.
  it("aCallWhoseSessionWasAlreadyRefreshedReSendsWithoutAnotherRefresh", async () => {
    const lateAnswer = deferred<Response>();
    let meCalls = 0;
    fetchMock.mockImplementation((url: string, init: RequestInit) => {
      if (url.endsWith("/auth/refresh")) return Promise.resolve(resp(200, TOKENS_B));
      meCalls += 1;
      if (meCalls === 1) return lateAnswer.promise; // this call's 401 is slow to arrive
      const auth = (init.headers as Record<string, string>).authorization;
      return Promise.resolve(auth === "Bearer tok-B" ? resp(200, { id: "u1" }) : resp(401, { detail: "expired" }));
    });
    const slow = api.me();
    await flush();
    await expect(api.me()).resolves.toEqual({ id: "u1" }); // 401 → refresh → tok-B
    lateAnswer.resolve(resp(401, { detail: "expired" }));
    await expect(slow).resolves.toEqual({ id: "u1" });
    expect(refreshCalls()).toBe(1);
  });

  // The reviewer's case: the session was rotated by a sibling, then ended elsewhere (a password
  // change bumps token_version). The dead session must not stay stored.
  it("a session rotated by a sibling and then rejected is ended", async () => {
    const ended = vi.fn();
    window.addEventListener(SESSION_ENDED_EVENT, ended);
    try {
      const lateAnswer = deferred<Response>();
      let meCalls = 0;
      fetchMock.mockImplementation((url: string) => {
        if (url.endsWith("/auth/refresh")) {
          return Promise.resolve(
            refreshCalls() === 1 ? resp(200, TOKENS_B) : resp(401, { detail: "invalid refresh token" }),
          );
        }
        meCalls += 1;
        if (meCalls === 1) return lateAnswer.promise;
        return Promise.resolve(meCalls === 3 ? resp(200, { id: "u1" }) : resp(401, { detail: "expired" }));
      });
      const slow = api.me().catch((e: unknown) => e);
      await flush();
      await expect(api.me()).resolves.toEqual({ id: "u1" }); // rotates tok-A → tok-B
      lateAnswer.resolve(resp(401, { detail: "expired" })); // …and tok-B is now dead too
      expect(isSessionRejected(await slow)).toBe(true);
      expect(hasSession()).toBe(false);
      expect(ended).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener(SESSION_ENDED_EVENT, ended);
    }
  });

  // A network block is a JSON 503 on purpose: every patient behind the network would be signed
  // out by a 401 or 403.
  it("aBlockedRefreshKeepsTheSession", async () => {
    const ended = vi.fn();
    window.addEventListener(SESSION_ENDED_EVENT, ended);
    try {
      const refusal = resp(503, {
        detail: { code: "network_blocked", message: "This network is temporarily blocked. Try again later." },
      });
      refusal.headers.set("Retry-After", "120");
      fetchMock
        .mockResolvedValueOnce(resp(401, { detail: "expired" })) // GET /me
        .mockResolvedValueOnce(refusal); // POST /auth/refresh
      const err = await api.me().catch((e: unknown) => e);
      expect(isSessionRejected(err)).toBe(false);
      expect(hasSession()).toBe(true);
      expect(storedTokens()?.access_token).toBe("tok-A");
      expect(ended).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener(SESSION_ENDED_EVENT, ended);
    }
  });

  // The browser session holds a 503's Retry-After as a cooldown that only the deadline ends, so a
  // lifted block reaches an open tab when that wait runs out. This is why the server caps the
  // header (BLOCK_RETRY_AFTER_MAX_S in app/services/secops/blocks.py) below the life of a block.
  it("aLiftedBlockReachesAnOpenTabOnceTheWaitEnds", async () => {
    const start = Date.now();
    const clock = vi.spyOn(Date, "now").mockReturnValue(start);
    let lifted = false;
    fetchMock.mockImplementation((url: string, init: RequestInit) => {
      if (url.endsWith("/auth/refresh")) {
        if (lifted) return Promise.resolve(resp(200, TOKENS_B));
        const refusal = resp(503, { detail: { code: "network_blocked", message: "Blocked." } });
        refusal.headers.set("Retry-After", "60");
        return Promise.resolve(refusal);
      }
      const auth = (init.headers as Record<string, string>).authorization;
      return Promise.resolve(auth === "Bearer tok-B" ? resp(200, { id: "u1" }) : resp(401, { detail: "expired" }));
    });
    try {
      expect(isSessionRejected(await api.me().catch((e: unknown) => e))).toBe(false);
      lifted = true;
      await api.me().catch((e: unknown) => e);
      expect(refreshCalls()).toBe(1); // cooling down: the tab does not ask yet
      clock.mockReturnValue(start + 60_000 + 1_000);
      await expect(api.me()).resolves.toEqual({ id: "u1" });
      expect(refreshCalls()).toBe(2);
    } finally {
      clock.mockRestore();
    }
  });

  // refreshSession() (the event stream's reconnect) has no request of its own to clear the
  // session afterwards: a refresh token DossierMD rejects has to end the session right there.
  it("a refresh token DossierMD rejects ends the session, whoever asked", async () => {
    const ended = vi.fn();
    window.addEventListener(SESSION_ENDED_EVENT, ended);
    try {
      fetchMock.mockResolvedValueOnce(resp(401, { detail: "invalid refresh token" }));
      await expect(refreshSession()).resolves.toBe(false);
      expect(hasSession()).toBe(false);
      expect(ended).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener(SESSION_ENDED_EVENT, ended);
    }
  });
});

// A request-level sign-out left `user` set, so the UI looked signed in while every save 401'd.
describe("SESSION_ENDED_EVENT", () => {
  it("is announced when the server rejects the session", async () => {
    const ended = vi.fn();
    window.addEventListener(SESSION_ENDED_EVENT, ended);
    try {
      fetchMock
        .mockResolvedValueOnce(resp(401, { detail: "expired" }))
        .mockResolvedValueOnce(resp(401, { detail: "invalid refresh token" }));
      await expect(api.me()).rejects.toBeInstanceOf(ApiError);
      expect(ended).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener(SESSION_ENDED_EVENT, ended);
    }
  });

  it("is not announced when there was no session to end", async () => {
    clearTokens();
    const ended = vi.fn();
    window.addEventListener(SESSION_ENDED_EVENT, ended);
    try {
      clearTokens();
      expect(ended).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener(SESSION_ENDED_EVENT, ended);
    }
  });
});

// A password change bumps token_version, which kills the CALLER's tokens too, so the server
// answers with a fresh pair. Dropping it left the next 401 to read as DossierMD ending the session:
// signed out, drafts wiped, straight after a password change that worked.
describe("changing the password", () => {
  const changePassword = () => api.opaqueChangePasswordFinish({ opaque_ceremony_id: "ceremony", opaque_ke3: "proof", new_ceremony_id: "new", opaque_record: "record", user_keys: {} } as never);
  const flush = () => new Promise((r) => setTimeout(r, 0));
  const refreshCalls = () =>
    fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/auth/refresh")).length;
  /** The server after the bump: the change answers with TOKENS_B, and only tok-B authenticates. */
  const afterTheBump = (url: string, init: RequestInit) => {
    if (url.endsWith("/auth/opaque/change-password/finish")) return Promise.resolve(resp(200, TOKENS_B));
    if (url.endsWith("/auth/refresh")) return Promise.resolve(resp(401, { detail: "invalid refresh token" }));
    const auth = (init.headers as Record<string, string>).authorization;
    return Promise.resolve(auth === "Bearer tok-B" ? resp(200, { id: "u1" }) : resp(401, { detail: "expired" }));
  };

  it("aPasswordChangeKeepsTheCallerSignedIn", async () => {
    localStorage.setItem(WORKOUT_DRAFT_KEY, '{"exercises":[]}');
    const cleared = vi.fn();
    const ended = vi.fn();
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, cleared);
    window.addEventListener(SESSION_ENDED_EVENT, ended);
    try {
      fetchMock.mockImplementation(afterTheBump);
      await changePassword();
      expect(storedTokens()).toMatchObject({ access_token: "tok-B" });
      await expect(api.me()).resolves.toEqual({ id: "u1" });
      // The SAME sign-in continues: the draft stays and nothing announced a sign-out.
      expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).not.toBeNull();
      expect(cleared).not.toHaveBeenCalled();
      expect(ended).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, cleared);
      window.removeEventListener(SESSION_ENDED_EVENT, ended);
    }
  });

  // Saved as a new sign-in, the change would bump the session generation, and every call sent
  // before it would come back "Your session changed. Try again." instead of just re-sending.
  it("a call sent before the change re-sends with the new pair", async () => {
    const lateAnswer = deferred<Response>();
    let meCalls = 0;
    fetchMock.mockImplementation((url: string, init: RequestInit) => {
      if (url.endsWith("/me") && ++meCalls === 1) return lateAnswer.promise; // sent with tok-A
      return afterTheBump(url, init);
    });
    const slow = api.me();
    await flush();
    await changePassword();
    lateAnswer.resolve(resp(401, { detail: "expired" })); // tok-A died with the bump
    await expect(slow).resolves.toEqual({ id: "u1" });
    expect(refreshCalls()).toBe(0);
    expect(hasSession()).toBe(true);
  });

  it("a change answered after sign-out does not resurrect the session", async () => {
    const answer = deferred<Response>();
    fetchMock.mockReturnValueOnce(answer.promise);
    const change = changePassword().catch((e: unknown) => e);
    await flush();
    clearTokens(); // the user signs out while the change is on the wire
    answer.resolve(resp(200, TOKENS_B));
    await change.catch(() => {});
    expect(hasSession()).toBe(false);
  });

  it("a change answered after a sign-out in another tab does not resurrect the session", async () => {
    const sibling = createSiblingSession(); await sibling.bootstrap();
    const answer = deferred<Response>();
    fetchMock.mockReturnValueOnce(answer.promise);
    const change = changePassword().catch((e: unknown) => e);
    await flush();
    sibling.end();
    answer.resolve(resp(200, TOKENS_B));
    await change.catch(() => {});
    expect(hasSession()).toBe(false);
    expect(sibling.snapshot()).toBeNull(); sibling.dispose();
  });

  /** A token shaped like the server's: a JWT whose `sub` is the user it was issued to. */
  const jwt = (sub: string, n: number) => {
    const part = (o: object) => btoa(JSON.stringify(o)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
    return `${part({ alg: "HS256", typ: "JWT" })}.${part({ sub, tv: n })}.sig`;
  };
  const pairFor = (sub: string, n: number) => ({
    access_token: jwt(sub, n),
    refresh_token: `${jwt(sub, n)}r`,
    token_type: "bearer",
  });

  it("never restores A after C signs in in another tab", async () => {
    await saveTokens(pairFor("user-a", 1));
    const sibling = createSiblingSession(); await sibling.bootstrap();
    const answer = deferred<Response>();
    fetchMock.mockReturnValueOnce(answer.promise);
    const change = changePassword().catch((e: unknown) => e);
    await flush();
    // Another tab: A signs out, then C signs in.
    sibling.end();
    const signin = saveTokens(pairFor("user-c", 1), {}, sibling);
    answer.resolve(resp(200, pairFor("user-a", 2)));
    await signin;
    await change.catch(() => {});
    expect(storedTokens()?.access_token).not.toBe(pairFor("user-a", 2).access_token);
    expect(sibling.snapshot()?.access_token).toBe(pairFor("user-c", 1).access_token); sibling.dispose();
  });

  // A refresh during the change rotates the stored pair to one minted BEFORE the bump, which the
  // bump kills: dropping the change's pair then leaves a dead session that signs out on next use.
  it("a change answered after another tab refreshed the same session keeps the change's pair", async () => {
    await saveTokens(pairFor("user-a", 1));
    const sibling = createSiblingSession(); await sibling.bootstrap();
    const answer = deferred<Response>();
    fetchMock.mockReturnValueOnce(answer.promise);
    const change = changePassword().catch((e: unknown) => e);
    await flush();
    const refresh = sibling.refresh(sibling.snapshot());
    expect(refreshCalls()).toBe(0);
    // The sibling is queued behind the real credential-change lock.
    answer.resolve(resp(200, pairFor("user-a", 2)));
    await change.catch(() => {});
    expect(await refresh).toBe("ok"); expect(refreshCalls()).toBe(0);
    expect(storedTokens()).toMatchObject({ access_token: pairFor("user-a", 2).access_token });
    expect(sibling.snapshot()?.access_token).toBe(pairFor("user-a", 2).access_token); sibling.dispose();
  });

  // An older API answering 204, or a JSON 2xx with no tokens in it: the change worked, so neither
  // may throw, and neither may store a pair every later call would send as `Bearer undefined`.
  it.each([
    ["a 204", resp(204)],
    ["a body with no tokens", resp(200, {})],
  ])("an answer that carries no browser session (%s) is unconfirmed and keeps the owner", async (_, answer) => {
    fetchMock.mockResolvedValueOnce(answer);
    await expect(changePassword()).rejects.toThrow(/confirm/);
    expect(storedTokens()).toMatchObject({ access_token: "tok-A" });
  });
});

/** An SSE response whose body the test controls; it errors when the request is aborted, the
 *  way a real fetch body does. */
function streamResp(init: RequestInit | undefined, frames: string[], end = true) {
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      for (const f of frames) c.enqueue(new TextEncoder().encode(f));
      if (end) c.close();
      else init?.signal?.addEventListener("abort", () => c.error(new DOMException("aborted", "AbortError")));
    },
  });
  return {
    ok: true,
    status: 200,
    statusText: "OK",
    headers: new Headers({ "content-type": "text/event-stream" }),
    body,
  } as unknown as Response;
}

/** A fetch that never answers — only an abort settles it. */
function hangingFetch(_url: string, init?: RequestInit) {
  return new Promise<Response>((_, reject) =>
    init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))),
  );
}

// The assistant stream is the one authenticated call outside request().
describe("assistantChatStream", () => {
  it("streams tokens and resolves with the result", async () => {
    fetchMock.mockImplementation((_u: string, init?: RequestInit) =>
      Promise.resolve(
        streamResp(init, [
          'data: {"type":"token","text":"Hi"}\n\n',
          'data: {"type":"done","thread_id":"t1","citations":[]}\n\n',
        ]),
      ),
    );
    const tokens: string[] = [];
    await expect(assistantChatStream("fam", { question: "q" }, (t) => tokens.push(t))).resolves.toEqual({
      thread_id: "t1",
      citations: [],
    });
    expect(tokens).toEqual(["Hi"]);
  });

  it("assistantStreamOfflineRefreshKeepsTheSession", async () => {
    localStorage.setItem(WORKOUT_DRAFT_KEY, '{"exercises":[]}');
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" })) // the stream
      .mockRejectedValueOnce(new TypeError("Failed to fetch")); // the refresh — the network dropped
    await expect(assistantChatStream("fam", { question: "q" }, () => {})).rejects.toBeInstanceOf(NetworkError);
    expect(hasSession()).toBe(true);
    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).not.toBeNull();
  });

  it("assistantStreamHtml401KeepsTheSession", async () => {
    fetchMock.mockResolvedValueOnce(htmlResp(401));
    await expect(assistantChatStream("fam", { question: "q" }, () => {})).rejects.toBeInstanceOf(NetworkError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(hasSession()).toBe(true);
  });

  it("clears the session only when the server rejects the refresh", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" }))
      .mockResolvedValueOnce(resp(401, { detail: "invalid refresh token" }));
    await expect(assistantChatStream("fam", { question: "q" }, () => {})).rejects.toMatchObject({ status: 401 });
    expect(hasSession()).toBe(false);
  });

  it("theAssistantStreamCarriesADeadline", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(hangingFetch);
    let outcome: unknown = "still pending";
    assistantChatStream("fam", { question: "q" }, () => {}).catch((e: unknown) => (outcome = e));
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS + 1);
    expect(outcome).toBeInstanceOf(NetworkError);
    expect(offlineNow()).toBe(true);
  });

  it("aStalledAssistantStreamRejectsWithNetworkError", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation((_u: string, init?: RequestInit) =>
      Promise.resolve(streamResp(init, ['data: {"type":"token","text":"Hel"}\n\n'], false)),
    );
    const tokens: string[] = [];
    let outcome: unknown = "still pending";
    assistantChatStream("fam", { question: "q" }, (t) => tokens.push(t)).catch((e: unknown) => (outcome = e));
    // The headers arrived, so the header deadline no longer applies: a long answer may stream.
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS + 1);
    expect(outcome).toBe("still pending");
    await vi.advanceTimersByTimeAsync(LONG_REQUEST_TIMEOUT_MS);
    expect(outcome).toBeInstanceOf(NetworkError);
    expect(tokens).toEqual(["Hel"]);
  });

  it("the caller's Stop is not an outage", async () => {
    fetchMock.mockImplementation(hangingFetch);
    const stop = new AbortController();
    const call = assistantChatStream("fam", { question: "q" }, () => {}, stop.signal).catch((e: unknown) => e);
    stop.abort();
    const err = await call;
    expect(err).not.toBeInstanceOf(NetworkError);
    expect((err as DOMException).name).toBe("AbortError");
    expect(offlineNow()).toBe(false);
  });
});

// The realtime ticket used a bare fetch — no deadline, no gate, and a 502 read as "no session".
describe("mintEventStreamUrl", () => {
  it("returns the stream URL for a minted ticket", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { ticket: "t 1" }));
    await expect(mintEventStreamUrl()).resolves.toMatch(/\/events\?ticket=t%201&origin=[0-9a-f]{32}$/);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(/\/events\/ticket$/);
    expect(init.method).toBe("POST");
    expect(init.signal).toBeInstanceOf(AbortSignal);
  });

  it("carries an opaque base64url ticket byte-for-byte and stores nothing", async () => {
    // 43 canonical base64url characters with `-` and `_`, no dots: never decoded as a JWT.
    const opaque = "Ab-_" + "A".repeat(38) + "w";
    fetchMock.mockResolvedValueOnce(resp(200, { ticket: opaque }));
    const url = await mintEventStreamUrl();
    const query = new URL(url!, "https://health.example.org").searchParams;
    expect([...query.keys()]).toEqual(["ticket", "origin"]);
    expect(query.get("ticket") === opaque).toBe(true);
    const stored = Object.keys(localStorage)
      .map((k) => localStorage.getItem(k) ?? "")
      .concat(Object.keys(sessionStorage).map((k) => sessionStorage.getItem(k) ?? ""));
    expect(stored.some((v) => v.includes(opaque))).toBe(false);
  });

  it("aMintIs502NetworkErrorNotNull", async () => {
    fetchMock.mockResolvedValueOnce(htmlResp(502));
    await expect(mintEventStreamUrl()).rejects.toBeInstanceOf(NetworkError);
  });

  it("is null once the server rejects the session", async () => {
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" }))
      .mockResolvedValueOnce(resp(401, { detail: "invalid refresh token" }));
    await expect(mintEventStreamUrl()).resolves.toBeNull();
  });

  it("is null with no session, without a request", async () => {
    clearTokens();
    await expect(mintEventStreamUrl()).resolves.toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

// A body cut off mid-download rejects at blob(), not at fetch().
describe("binary downloads", () => {
  it("aDownloadBodyAbortIsNetworkError", async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      statusText: "OK",
      headers: new Headers({ "content-type": "application/pdf" }),
      blob: () => Promise.reject(new DOMException("The operation was aborted.", "AbortError")),
    } as unknown as Response);
    await expect(api.downloadDocument("fam", "d1")).rejects.toBeInstanceOf(NetworkError);
    expect(offlineNow()).toBe(true);
  });
});

describe("read response correlation metadata", () => {
  const id = "c2959ed8-d071-45dd-970b-ad3570aeeae6";
  it.each(["GET", "POST read"])("classifies a fully received malformed JSON body on %s as unavailable without a reference", async (method) => {
    fetchMock.mockResolvedValueOnce(new Response("[}", {
      status: 200, headers: { "Content-Type": "application/json", "X-Request-ID": id },
    }));
    const error = await (method === "GET" ? api.listNotifications("fam") :
      api.estimateFood("fam", { member_id: "m", description: "fictional meal" })).catch((e: unknown) => e);
    expect(readFailure(error)).toEqual({ kind: "unavailable" });
    expect(error).not.toHaveProperty("requestId");
    expect(storedTokens()?.access_token).toBe("tok-A");
    expect(offlineNow()).toBe(false);
  });
  it("preserves write handling for a malformed JSON response", async () => {
    fetchMock.mockResolvedValueOnce(new Response("[}", {
      status: 200, headers: { "Content-Type": "application/json", "X-Request-ID": id },
    }));
    await expect(api.createMeasurement("fam", { member_id: "m", metric_type: "weight", value: 70 }))
      .rejects.toBeInstanceOf(NetworkError);
    expect(storedTokens()?.access_token).toBe("tok-A");
  });
  it.each([id, "bad", undefined])("captures only valid JSON response references: %s", async (reference) => {
    const response = resp(500, { detail: "PRIVATE NOTE" });
    if (reference) response.headers.set("X-Request-ID", reference);
    fetchMock.mockResolvedValue(response);
    await expect(api.listNotifications("fam")).rejects.toMatchObject({
      status: 500, isApiResponse: true, requestId: reference === id ? id : undefined,
    });
    expect(storedTokens()?.access_token).toBe("tok-A");
  });
  it.each([403, 502])("does not trust a proxy %s reference or end the session", async (status) => {
    const response = htmlResp(status);
    response.headers.set("X-Request-ID", id);
    fetchMock.mockResolvedValue(response);
    const error = await api.listNotifications("fam").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(NetworkError);
    expect(error).not.toHaveProperty("requestId");
    expect(storedTokens()?.access_token).toBe("tok-A");
  });
  it("captures the streaming handshake's JSON failure reference", async () => {
    const response = resp(500, { detail: "PRIVATE NOTE" });
    response.headers.set("X-Request-ID", id);
    fetchMock.mockResolvedValue(response);
    await expect(assistantChatStream("fam", { question: "q" }, () => {})).rejects.toMatchObject({
      status: 500, isApiResponse: true, requestId: id,
    });
  });
});
