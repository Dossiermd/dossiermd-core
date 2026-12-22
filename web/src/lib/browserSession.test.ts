import { afterEach, expect, it, vi } from "vitest";
import { newBrowserOperationId, parseAuthMessage, takeLegacyTokens } from "@dossiermd/shared/browserSession";
import { access, CONTEXT, json, refusal, sessionHarness } from "./browserSession.testSupport";
import { createAdminBrowserSession } from "../../../admin/src/lib/browserSession";
import { deferred } from "./browserSession.fixtures";
import { browserPrimitives } from "./browserSession.primitives";

afterEach(() => vi.useRealTimers());
import { realmVectors } from "./browserSession.vectors";
realmVectors("user");

it.each([{ ifAvailable: true, signal: new AbortController().signal }, { ifAvailable: true, steal: true }])(
  "the lock primitive rejects incompatible availability-probe options %j", async (options) => {
    const { locks } = browserPrimitives();
    await expect(locks.request("probe", options, () => {})).rejects.toMatchObject({ name: "NotSupportedError" });
  },
);

it("only the registering tab waits for acknowledgement, including after sibling publication", async () => {
  const h = sessionHarness(); const sibling = h.make();
  const response = { ...access(), recovery_code: "synthetic recovery phrase", recovery_message: "Save it" };
  await h.session.beginSignin();
  expect(await h.session.completeSignin(async () => response)).toBe(response);
  await sibling.bootstrap();
  expect(sibling.state()).toBe("active");
  expect(h.session.state()).toBe("recovery_pending");
  expect(sibling.snapshot()?.access_token).toBe(response.access_token);
  expect(h.session.snapshot()).not.toHaveProperty("recovery_code");
  expect(sibling.snapshot()).not.toHaveProperty("recovery_message");
  expect(JSON.stringify(h.messages)).not.toContain(response.recovery_code);
  expect(JSON.stringify(h.messages)).not.toContain("recovery_message");
  expect([...Array(h.storage.length)].map((_, i) => h.storage.getItem(h.storage.key(i)!)).join()).not.toContain("recovery");
  h.session.acknowledgeRecovery(); expect(h.session.state()).toBe("active");
  h.session.dispose(); sibling.dispose();
});

it("a passkey factor challenge publishes no session and keeps the reservation for its completion", async () => {
  const h = sessionHarness();
  await h.session.beginSignin();
  const challenge = { passkey_required: true, challenge: "factor" };
  expect(await h.session.completeSignin(async () => challenge)).toBe(challenge);
  expect(h.session.snapshot()).toBeNull();
  const session = access();
  expect(await h.session.completeSignin(async () => session)).toBe(session);
  expect(h.session.snapshot()?.access_token).toBe(session.access_token);
  h.session.dispose();
});

it("patient and admin coordinators acquire independent named locks on the same browser", async () => {
  const h = sessionHarness(); const a = sessionHarness("admin", h.browser);
  const operator = a.session;
  await h.session.bootstrap();
  const release = deferred<Response>(); const started = deferred<void>();
  h.queue(() => { started.resolve(); return release.promise; });
  const refresh = h.session.refresh(h.session.snapshot()); await started.promise;
  const bootstrap = operator.bootstrap();
  try {
    for (let i = 0; i < 40; i++) await Promise.resolve();
    expect(a.count("refresh")).toBe(1);
    expect(operator.snapshot()).not.toBeNull();
    expect(h.session.snapshot()?.refresh_generation).toBe(1);
  } finally {
    release.resolve(json(access(2))); await Promise.all([refresh, bootstrap]);
    h.session.dispose(); operator.dispose();
  }
});

it("both realms isolate named channels, browser events and storage records in one browser", async () => {
  const h = sessionHarness(); h.session.dispose();
  const a = sessionHarness("admin"); a.session.dispose();
  const received = vi.fn(); const patientReceived = vi.fn();
  const { onBoundary: _discard, ...config } = h.config;
  const { createPatientBrowserSession } = await import("./browserSession");
  const observeChannel = (receive: typeof received) => (name: string) => {
    const c = config.createChannel!(name);
    let handler: typeof c.onmessage = null;
    Object.defineProperty(c, "onmessage", { get: () => (event: MessageEvent) => { receive(event); handler?.call(c, event); }, set: (value) => { handler = value; } });
    return c;
  };
  const patient = createPatientBrowserSession({ ...config, createChannel: observeChannel(patientReceived) });
  const operator = createAdminBrowserSession({ ...config, fetch: a.fetcher, createChannel: observeChannel(received) });
  const patientBoundary = vi.fn(); const operatorBoundary = vi.fn(); const operatorState = vi.fn(); const patientState = vi.fn();
  window.addEventListener("dm-browser-boundary", patientBoundary);
  window.addEventListener("dm-admin-browser-boundary", operatorBoundary);
  window.addEventListener("dm-admin-browser-state", operatorState);
  window.addEventListener("dm-browser-state", patientState);
  try {
    await Promise.all([patient.bootstrap(), operator.bootstrap()]);
    received.mockClear(); operatorState.mockClear();
    const owner = operator.snapshot();
    const storage = [...Array(h.storage.length)].map((_, i) => h.storage.key(i)!)
      .filter((k) => k.startsWith("dm-admin-")).map((k) => [k, h.storage.getItem(k)]);
    await patient.logout();
    h.events.dispatchEvent(new Event("storage"));
    expect(received).not.toHaveBeenCalled();
    expect(patientBoundary).toHaveBeenCalledTimes(1);
    expect(operatorBoundary).not.toHaveBeenCalled(); expect(operatorState).not.toHaveBeenCalled();
    expect(operator.snapshot()).toEqual(owner);
    expect(storage.length).toBeGreaterThan(0);
    for (const [key, value] of storage) expect(h.storage.getItem(key!)).toBe(value);
    expect(h.storage.getItem("dm-admin-session-boundary")).toBeNull();
    expect(h.storage.getItem("dm-session-boundary")).not.toBeNull();
    const patientRecords = [...Array(h.storage.length)].map((_, i) => h.storage.key(i)!)
      .filter((k) => !k.startsWith("dm-admin-")).map((k) => [k, h.storage.getItem(k)]);
    patientReceived.mockClear(); patientState.mockClear(); patientBoundary.mockClear();
    await operator.logout();
    expect(patientReceived).not.toHaveBeenCalled(); expect(patientState).not.toHaveBeenCalled(); expect(patientBoundary).not.toHaveBeenCalled();
    for (const [key, value] of patientRecords) expect(h.storage.getItem(key!)).toBe(value);
    expect(operatorBoundary).toHaveBeenCalledTimes(1);
  } finally {
    patient.dispose(); operator.dispose();
    window.removeEventListener("dm-browser-boundary", patientBoundary);
    window.removeEventListener("dm-admin-browser-boundary", operatorBoundary);
    window.removeEventListener("dm-admin-browser-state", operatorState);
    window.removeEventListener("dm-browser-state", patientState);
  }
});

it("deletes and allowlists historical patient tokens, and discards admin authority", () => {
  localStorage.setItem("mm-tokens", JSON.stringify({ access_token: "old-access", refresh_token: "old-refresh", recovery_code: "old-recovery" }));
  expect(takeLegacyTokens(localStorage, "user")).toEqual({ refresh_token: "old-refresh" });
  expect(localStorage.getItem("mm-tokens")).toBeNull();
  localStorage.setItem("mm_admin_access", "old-access"); localStorage.setItem("mm_admin_refresh", "old-refresh");
  expect(takeLegacyTokens(localStorage, "admin")).toBeNull();
  expect(localStorage.getItem("mm_admin_refresh")).toBeNull();
});
it("generates canonical 32-byte IDs and rejects untrusted messages", () => {
  const id = newBrowserOperationId(); expect(/^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$/.test(id)).toBe(true);
  expect(parseAuthMessage({ version: 1, kind: "refresh", realm: "user", generation: -1 })).toBeNull();
  expect(parseAuthMessage({ realm: "admin", refresh_token: "synthetic" })).toBeNull();
});

it("simultaneous captured legacy values adopt the first cookie without reserving twice", async () => {
  const h = sessionHarness(); h.noCookie(); h.session.dispose();
  const make = () => { h.storage.setItem("mm-tokens", JSON.stringify({ refresh_token: "legacy" })); return h.make(); };
  const a = make(); const b = make();
  await Promise.all([a.bootstrap(), b.bootstrap()]);
  expect(h.count("legacy-exchange")).toBe(1);
  expect(h.sent.filter((r) => r.body.action === "begin_signin")).toHaveLength(1);
  expect(a.snapshot()?.session_id).toBe(b.snapshot()?.session_id); expect(a.snapshot()).not.toBeNull();
  expect(h.boundaryCount).toBe(0); a.dispose(); b.dispose();
});
it("adopts a healthy cookie even with a captured legacy candidate", async () => {
  const h = sessionHarness(); h.session.dispose();
  h.storage.setItem("mm-tokens", JSON.stringify({ refresh_token: "legacy" })); const a = h.make();
  await a.bootstrap(); expect(h.count("legacy-exchange")).toBe(0);
  expect(h.sent.some((r) => r.body.action === "begin_signin")).toBe(false); a.dispose();
});
it("retries a matching migration with exactly the same begin/exchange IDs after lost responses", async () => {
  const h = sessionHarness(); h.noCookie(); h.session.dispose();
  h.storage.setItem("mm-tokens", JSON.stringify({ refresh_token: "legacy" })); const a = h.make();
  // context read, cookie failure, reservation, exchange response lost before cookie application
  h.queue(json({ context_id: CONTEXT, epoch: 2 })); h.queue(refusal());
  h.queue(json({ context_id: CONTEXT, epoch: 2 })); h.queue(json({ context_id: CONTEXT, epoch: 3 })); h.queue(() => Promise.reject(new TypeError("offline")));
  await a.bootstrap(); const signin = h.pending("signin"); const exchange = h.pending("refresh");
  expect(signin.reason).toBe("migration"); expect(exchange.session_id).toBeNull();
  h.storage.setItem("mm-tokens", JSON.stringify({ refresh_token: "legacy" })); const b = h.make();
  h.queue(json({ context_id: CONTEXT, epoch: 3 })); h.queue(refusal()); h.queue(json(access(0)));
  await b.bootstrap(); expect(b.snapshot()).not.toBeNull();
  expect(h.sent.filter((r) => r.path.endsWith("legacy-exchange")).map((r) => r.body.request_id)).toEqual([exchange.request_id, exchange.request_id]);
  expect(h.sent.filter((r) => r.body.action === "begin_signin")).toHaveLength(1);
  a.dispose(); b.dispose();
});
it("a transient cookie probe cannot authorize legacy reservation", async () => {
  const h = sessionHarness(); h.session.dispose(); h.noCookie();
  h.storage.setItem("mm-tokens", JSON.stringify({ refresh_token: "legacy" })); const a = h.make();
  h.queue(json({ context_id: CONTEXT, epoch: 2 })); h.queue(refusal(503)); await a.bootstrap();
  expect(h.sent.some((r) => r.body.action === "begin_signin")).toBe(false); expect(h.boundaryCount).toBe(0); a.dispose();
});

it("a non-holder can probe first, then adopts the holder's migration without a draft boundary", async () => {
  const h = sessionHarness(); h.noCookie(); h.session.dispose();
  const follower = h.make(); await follower.bootstrap(); expect(follower.snapshot()).toBeNull();
  h.storage.setItem("mm-tokens", JSON.stringify({ refresh_token: "legacy" })); const holder = h.make();
  await holder.bootstrap(); await follower.bootstrap();
  expect(follower.snapshot()?.session_id).toBe(holder.snapshot()?.session_id);
  expect(h.sent.filter((r) => r.body.action === "begin_signin")).toHaveLength(1);
  expect(h.boundaryCount).toBe(0); holder.dispose(); follower.dispose();
});
it("a first-cookie crash without an in-memory legacy copy cannot reserve over pending migration", async () => {
  const h = sessionHarness(); h.noCookie(); h.session.dispose();
  h.storage.setItem("mm-tokens", JSON.stringify({ refresh_token: "legacy" })); const a = h.make();
  h.queue(json({ context_id: CONTEXT, epoch: 2 })); h.queue(refusal()); h.queue(json({ context_id: CONTEXT, epoch: 2 }));
  h.queue(json({ context_id: CONTEXT, epoch: 3 })); h.queue(() => Promise.reject(new TypeError("lost")));
  await a.bootstrap(); a.dispose(); const b = h.make();
  h.queue(json({ context_id: CONTEXT, epoch: 3 })); h.queue(refusal()); await b.bootstrap();
  expect(b.state()).toBe("migration_unavailable");
  expect(h.sent.filter((r) => r.body.action === "begin_signin")).toHaveLength(1);
  expect(h.pending("signin")).not.toBeNull(); b.dispose();
});
it("a lost begin response is retried with the same operation before exchange", async () => {
  const h = sessionHarness(); h.noCookie(); h.session.dispose();
  h.storage.setItem("mm-tokens", JSON.stringify({ refresh_token: "legacy" })); const a = h.make();
  h.queue(json({ context_id: CONTEXT, epoch: 2 })); h.queue(refusal()); h.queue(json({ context_id: CONTEXT, epoch: 2 }));
  h.queue(() => Promise.reject(new TypeError("lost"))); await a.bootstrap();
  const operation = h.pending("signin").operation_id;
  h.queue(json({ context_id: CONTEXT, epoch: 2 })); h.queue(refusal()); h.queue(json({ context_id: CONTEXT, epoch: 3 })); h.queue(json(access(0)));
  await a.bootstrap();
  expect(a.snapshot()).not.toBeNull();
  expect(h.sent.filter((r) => r.body.action === "begin_signin").map((r) => r.body.operation_id)).toEqual([operation, operation]); a.dispose();
});
it("a stale captured candidate cannot overtake explicit sign-in or logout", async () => {
  const h = sessionHarness(); h.noCookie(); h.session.dispose();
  h.storage.setItem("mm-tokens", JSON.stringify({ refresh_token: "legacy" })); const a = h.make();
  const b = h.make(); b.end(); await a.bootstrap();
  expect(h.count("legacy-exchange")).toBe(0);
  expect(h.sent.some((r) => r.body.action === "begin_signin")).toBe(false); a.dispose(); b.dispose();
});
it("blocked cookies are detected before sign-in credential issuance", async () => {
  const h = sessionHarness();
  h.queue(json({ context_id: CONTEXT, epoch: 2 })); h.queue(json({ context_id: "33333333-3333-4333-8333-333333333333", epoch: 0 }));
  await expect(h.session.beginSignin()).rejects.toThrow(/cookies/);
  expect(h.session.state()).toBe("cookies_blocked"); expect(h.sent.some((r) => r.body.action === "begin_signin")).toBe(false); h.session.dispose();
});
it("storage failure during refresh clears the owner and attempts bound context logout", async () => {
  const h = sessionHarness(); await h.establishSession();
  h.storage.setItem = () => { throw new DOMException("Blocked", "SecurityError"); };
  await h.session.refresh(h.session.snapshot());
  expect(h.session.snapshot()).toBeNull(); expect(h.session.state()).toBe("capability_blocked");
  await Promise.resolve(); await Promise.resolve();
  expect(h.count("logout")).toBe(1); h.session.dispose();
});

it("boundary callbacks may synchronously read identity after storage has failed", async () => {
  const h = sessionHarness(); h.session.dispose();
  let calls = 0;
  let a: ReturnType<typeof h.make>;
  const { createPatientBrowserSession } = await import("./browserSession");
  a = createPatientBrowserSession({ ...h.config, onBoundary: () => { calls++; a.identity(); } });
  await a.bootstrap();
  h.storage.getItem = () => { throw new DOMException("Blocked", "SecurityError"); };
  expect(() => a.snapshot()).not.toThrow(); expect(calls).toBe(1); expect(a.state()).toBe("capability_blocked"); a.dispose();
});

it("refuses a reservation epoch outside JavaScript's exact integer range", async () => {
  const h = sessionHarness();
  h.queue(json({ context_id: CONTEXT, epoch: Number.MAX_SAFE_INTEGER }));
  h.queue(json({ context_id: CONTEXT, epoch: Number.MAX_SAFE_INTEGER }));
  h.queue(json({ context_id: CONTEXT, epoch: Number.MAX_SAFE_INTEGER + 1 }));
  await expect(h.session.beginSignin()).rejects.toThrow(); h.session.dispose();
});

it("an acknowledged credential replacement retires only its predecessor's pending refresh", async () => {
  const h = sessionHarness(); await h.establishSession();
  h.queue(() => Promise.reject(new TypeError("lost refresh response")));
  await h.session.refresh(h.session.snapshot()); expect(h.pending("refresh")).not.toBeNull();
  await h.session.credentialChange(async () => access(0, "replacement", "44444444-4444-4444-8444-444444444444"));
  expect(h.pending("refresh")).toBeNull();
  expect(h.session.snapshot()?.session_id).toBe("44444444-4444-4444-8444-444444444444"); h.session.dispose();
});

it("demo intent rechecks a later cookie under the mutation lock before any boundary or reservation", async () => {
  const h = sessionHarness(); h.noCookie(); await h.session.bootstrap();
  expect(h.session.state()).toBe("signed_out");
  // A login in a tab whose publication has not arrived yet: only HTTP can verify it.
  h.queue(json({ context_id: CONTEXT, epoch: 3 })); h.queue(json(access(0)));
  const mint = vi.fn(async () => access(0));
  const before = h.boundaryCount;
  await expect(h.session.completeSignin(mint, { onlyWhenSignedOut: true })).rejects.toThrow("Open the demo in a separate browser profile");
  expect(mint).not.toHaveBeenCalled();
  expect(h.sent.filter((r) => r.body.action === "begin_signin")).toHaveLength(0);
  expect(h.boundaryCount).toBe(before);
  expect(h.session.snapshot()).not.toBeNull();
  h.session.dispose();
});

const OLD_CONTEXT = "33333333-3333-4333-8333-333333333333";
it("work left over from a context the server no longer knows does not block the demo", async () => {
  // What a browser keeps across a reset or restored database: a refresh and a sign-in cut off mid-flight.
  const h = sessionHarness(); h.noCookie(); h.session.dispose();
  h.storage.setItem("dm-auth-refresh-pending", JSON.stringify({ realm: "user", context_id: OLD_CONTEXT, epoch: 7,
    session_id: null, generation: null, request_id: newBrowserOperationId() }));
  h.storage.setItem("dm-auth-signin-pending", JSON.stringify({ realm: "user", context_id: OLD_CONTEXT, expected_epoch: 7,
    operation_id: newBrowserOperationId(), reason: "signin", reserved_epoch: 8, boundary_nonce: null }));
  const a = h.make(); await a.bootstrap();
  expect(a.state()).toBe("signed_out");
  expect(h.pending("signin")).toBeNull(); expect(h.pending("refresh")).toBeNull();
  await a.completeSignin(async () => access(0), { onlyWhenSignedOut: true });
  expect(a.snapshot()).not.toBeNull(); a.dispose();
});

it("a demo start cut off half way can be started again", async () => {
  const h = sessionHarness(); h.noCookie();
  await expect(h.session.completeSignin(() => Promise.reject(new TypeError("closed")), { onlyWhenSignedOut: true })).rejects.toThrow();
  expect(h.pending("signin")).not.toBeNull(); h.session.dispose();
  const a = h.make(); await a.bootstrap();
  await a.completeSignin(async () => access(0), { onlyWhenSignedOut: true });
  expect(a.snapshot()).not.toBeNull(); a.dispose();
});

it("a half-done sign-in whose cookie did land still keeps the demo out of that record", async () => {
  const h = sessionHarness(); h.noCookie();
  await expect(h.session.completeSignin(() => Promise.reject(new TypeError("lost")))).rejects.toThrow();
  const mint = vi.fn(async () => access(0));
  h.queue(json({ context_id: CONTEXT, epoch: 3 })); h.queue(json(access(0)));
  await expect(h.session.completeSignin(mint, { onlyWhenSignedOut: true })).rejects.toThrow("signed in to your record");
  expect(mint).not.toHaveBeenCalled(); expect(h.pending("signin")).toBeNull(); h.session.dispose();
});

it("a demo start refused by a broken network leaves the sign-in under way usable", async () => {
  const h = sessionHarness(); h.noCookie();
  await expect(h.session.completeSignin(() => Promise.reject(new Error("wrong password")))).rejects.toThrow("wrong password");
  h.queue(() => Promise.reject(new TypeError("offline")));
  await expect(h.session.completeSignin(async () => access(0), { onlyWhenSignedOut: true })).rejects.toThrow();
  await h.session.completeSignin(async () => access(0));
  expect(h.session.snapshot()).not.toBeNull(); h.session.dispose();
});

it("demo intent cannot replace an unverified cookie on a broken network", async () => {
  const h = sessionHarness(); h.noCookie(); await h.session.bootstrap();
  h.queue(json({ context_id: CONTEXT, epoch: 2 }));
  h.queue(() => Promise.reject(new TypeError("offline")));
  const mint = vi.fn(async () => access(0));
  await expect(h.session.completeSignin(mint, { onlyWhenSignedOut: true })).rejects.toThrow("We couldn't check whether you're signed in");
  expect(mint).not.toHaveBeenCalled();
  expect(h.sent.filter((r) => r.body.action === "begin_signin")).toHaveLength(0);
  h.session.dispose();
});

it("explicit demo intent from a verified signed-out browser completes one reserved issuance", async () => {
  const h = sessionHarness(); h.noCookie(); await h.session.bootstrap();
  const mint = vi.fn(async () => access(0));
  try {
    await expect(h.session.completeSignin(mint, { onlyWhenSignedOut: true })).resolves.toMatchObject({ transport: "browser" });
    expect(mint).toHaveBeenCalledTimes(1);
    expect(h.sent.filter((r) => r.body.action === "begin_signin")).toHaveLength(1);
    expect(h.session.state()).toBe("active");
  } finally { h.session.dispose(); }
});


it.each([429, 503])("shares one owner-fenced refresh %s cooldown without blocking credential alternatives", async (status) => {
  vi.useFakeTimers(); vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
  const h = sessionHarness();
  try {
    await h.session.bootstrap();
    const owner = h.session.snapshot()!;
    const response = json({ detail: { code: status === 503 ? "security_store_unavailable" : "rate_limited", retry_after_seconds: 2 } }, status);
    response.headers.set("Retry-After", "120");
    response.headers.set("X-Request-ID", "d2959ed8-d071-45dd-970b-ad3570aeeae6");
    h.queue(response);
    const errors = await Promise.all(Array.from({ length: 20 }, () => h.session.refresh(owner).catch((e: unknown) => e)));
    const duration = status === 503 ? 5 : 120;
    expect(errors[0]).toBe("unreachable");
    expect(h.session.refreshFailure(owner)).toMatchObject({ status, requestId: "d2959ed8-d071-45dd-970b-ad3570aeeae6",
      retry: { retryAfterSeconds: duration, deadlineEpochSeconds: Date.now() / 1000 + duration } });
    expect(new Set(errors).size).toBe(1);
    await expect(h.session.refresh(owner)).resolves.toBe("unreachable");
    expect(h.count("refresh")).toBe(2);
    expect(h.session.snapshot()).toEqual(owner);
    expect(h.boundaryCount).toBe(0);
    await vi.advanceTimersByTimeAsync(duration * 1000);
    h.queue(json(access(2)));
    await expect(h.session.refresh(owner)).resolves.toBe("ok");
    expect(h.count("refresh")).toBe(3);

    const updated = h.session.snapshot()!;
    const again = json({ detail: { code: status === 503 ? "security_store_unavailable" : "rate_limited" } }, status);
    again.headers.set("Retry-After", "120"); h.queue(again);
    await h.session.refresh(updated).catch(() => {});
    await h.session.credentialChange(async () => access(3));
    h.queue(json(access(4)));
    await expect(h.session.refresh(h.session.snapshot())).resolves.toBe("ok");
    expect(h.session.snapshot()?.refresh_generation).toBe(4);
  } finally { h.session.dispose(); }
});


it("drops an elapsed refresh denial when the next refresh fails in transport", async () => {
  vi.useFakeTimers(); vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
  const h = sessionHarness();
  try {
    await h.session.bootstrap(); const owner = h.session.snapshot();
    const response = json({ detail: { code: "rate_limited" } }, 429);
    response.headers.set("Retry-After", "2"); h.queue(response);
    await h.session.refresh(owner);
    expect(h.session.refreshFailure(owner)).toBeDefined();
    await vi.advanceTimersByTimeAsync(2_000);
    h.queue(() => Promise.reject(new TypeError("offline")));
    await expect(h.session.refresh(owner)).resolves.toBe("unreachable");
    expect(h.session.refreshFailure(owner)).toBeUndefined();
  } finally { h.session.dispose(); }
});
