import { realmVectors } from "./browserSession.vectors";
realmVectors("admin");

// Test the actual admin API against the same real coordinator, with browser primitives only
// replaced. Relative imports prevent patient @ aliases from selecting the wrong API.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { access, CONTEXT, deferred, json } from "./browserSession.fixtures";
vi.mock("../../../admin/src/lib/browserSession", async (original) => {
  const actual = await original<typeof import("../../../admin/src/lib/browserSession")>();
  const { browserPrimitives } = await import("./browserSession.primitives");
  const browser = browserPrimitives(localStorage);
  return { ...actual, browserSession: actual.createAdminBrowserSession({ locks: browser.locks, ...browser.tab(), createChannel: browser.channel }) };
});
import { api as adminApi, ApiError as AdminApiError, isSessionRejected as adminSessionRejected, NetworkError as AdminNetworkError } from "../../../admin/src/lib/api";
import { browserSession as adminSession } from "../../../admin/src/lib/browserSession";
const adminFetch = vi.fn();
beforeEach(async () => {
  adminSession.end(); localStorage.clear(); adminFetch.mockReset(); vi.stubGlobal("fetch", adminFetch);
  adminFetch.mockResolvedValueOnce(json({ context_id: CONTEXT, epoch: 2 })).mockResolvedValueOnce(json(access()));
  await adminSession.bootstrap(); adminFetch.mockReset();
});
it("never returns an operator directory body after its session boundary", async () => {
  const body = deferred<unknown>();
  adminFetch.mockResolvedValue({ ...json(null), ok: true, status: 200, headers: new Headers({ "content-type": "application/json" }), json: () => body.promise });
  const result = adminApi.listPatientUsers().catch((e: unknown) => e);
  await Promise.resolve(); adminSession.end(); body.resolve([{ id: "previous-patient" }]);
  expect(await result).toBeInstanceOf(AdminNetworkError);
});
it("keeps the operator owner for a proxy 403", async () => {
  adminFetch.mockResolvedValue(new Response("Proxy", { status: 403, headers: { "content-type": "text/html" } }));
  await expect(adminApi.me()).rejects.toBeInstanceOf(AdminNetworkError);
  expect(adminSession.snapshot()).not.toBeNull();
});
it.each([undefined, "same-origin", "include"])("uses cookie credentials %s only for operator issuance", async (setting) => {
  vi.stubEnv("VITE_BROWSER_CREDENTIALS", setting);
  try {
    adminFetch.mockImplementation(async (url, init) => {
      if (String(url).endsWith("browser-context")) return json({ context_id: CONTEXT, epoch: JSON.parse(init.body).action === "begin_signin" ? 3 : 2 });
      return json(access());
    });
    await adminApi.me();
    const resource = adminFetch.mock.calls[0][1];
    expect(resource.headers.authorization).toBe("Bearer access-1");
    expect(new Request("https://api.example.com/api/admin/auth/me", resource).credentials).toBe("same-origin");
    // The passkey step is the operator issuer.
    await adminApi.operatorFactor({ challenge_id: "c-1", options: {} }, { id: "credential" });
    expect(adminFetch.mock.calls.filter(([url]) => String(url).endsWith("/factor/complete"))
      .every(([, init]) => init.credentials === (setting ?? "same-origin"))).toBe(true);
  } finally { vi.unstubAllEnvs(); }
});

it("classifies an intentional terminal refresh rejection as an API 401", async () => {
  adminFetch.mockResolvedValueOnce(json({ detail: "Access expired" }, 401))
    .mockResolvedValueOnce(json({ detail: { code: "revoked", message: "Session ended" } }, 401));
  const error = await adminApi.me().catch((e: unknown) => e);
  expect(error).toBeInstanceOf(AdminApiError);
  expect(error).toMatchObject({ status: 401 });
  expect(adminSessionRejected(error)).toBe(true);
  expect(adminSession.snapshot()).toBeNull();
});

it("fences a terminal rejection body if another operator signs in while it is read", async () => {
  const body = deferred<unknown>(); const reading = deferred<void>();
  adminFetch.mockResolvedValueOnce({ ...json(null, 401), status: 401, ok: false,
    headers: new Headers({ "content-type": "application/json" }), json: () => { reading.resolve(); return body.promise; } })
    .mockResolvedValueOnce(json({ detail: { code: "revoked" } }, 401));
  const request = adminApi.me().catch((e: unknown) => e);
  expect(await Promise.race([reading.promise.then(() => true), request.then(() => false)])).toBe(true);
  adminFetch.mockImplementation(async (url, init) => String(url).endsWith("browser-context") ?
    json({ context_id: CONTEXT, epoch: JSON.parse(init.body).action === "begin_signin" ? 3 : 2 }) : json(access(0, "new-operator")));
  await adminApi.operatorFactor({ challenge_id: "c-1", options: {} }, { id: "credential" });
  body.resolve({ detail: "Previous operator rejected" });
  const error = await request;
  expect(error).toBeInstanceOf(AdminNetworkError);
  expect(adminSessionRejected(error)).toBe(false);
  expect(adminSession.snapshot()?.access_token).toBe("new-operator");
});

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });
