// The client signal and the Update required state at the api layer (ADR-0062): every request
// carries the three build-constant headers, and DossierMD's own 426 `client_upgrade_required`
// shows the screen WITHOUT ending the session or touching storage.
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ApiError, LOCAL_PHI_CLEARED_EVENT, NetworkError, WORKOUT_DRAFT_KEY, api, assistantChatStream, deviceId, hasSession, isSessionRejected, serverRequiresOpaque, sessionIdentity } from "@/lib/api";
import { establishSession as saveTokens, storedSession } from "@/lib/browserSession.apiTestSupport";
import { CLIENT_CAPABILITIES, CLIENT_VERSION, SERVER_NEEDS_NEWER_APP } from "@/lib/clientSignal";
import { clearUpgradeRequired, upgradeRequired } from "@/lib/clientUpgrade";
import { resetOfflineState } from "@/lib/offlineState";
import { openPost } from "@/bootstrap/capability";

function resp(status: number, body?: unknown, contentType = "application/json") {
  return {
    ok: status >= 200 && status < 300, status, statusText: "STATUS_TEXT",
    headers: new Headers({ "content-type": contentType }),
    json: async () => { if (contentType !== "application/json") throw new SyntaxError("not json"); return body; },
    clone() { return this; },
  } as unknown as Response;
}
const upgrade426 = () => resp(426, { detail: { code: "client_upgrade_required", message: "Update to continue.", minimum_version: "9.0" } });
const fetchMock = vi.fn();
const sentHeaders = (call: number) => (fetchMock.mock.calls[call][1] as RequestInit).headers as Record<string, string>;
const SIGNAL = { "X-Client": "web", "X-Client-Version": CLIENT_VERSION, "X-Client-Capabilities": CLIENT_CAPABILITIES.join(",") };

beforeEach(async () => {
  localStorage.clear();
  sessionStorage.clear();
  resetOfflineState();
  clearUpgradeRequired();
  await saveTokens({ access_token: "tok-A", refresh_token: "ref-A", token_type: "bearer" });
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  clearUpgradeRequired();
});

describe("every request carries the client signal", () => {
  it("on an ordinary signed-in request, once each, equal to the build constants", async () => {
    fetchMock.mockResolvedValue(resp(200, { id: "u1" }));
    await api.me();
    const headers = sentHeaders(0);
    expect(headers).toMatchObject(SIGNAL);
    expect(headers.authorization).toBe("Bearer tok-A");
    // One spelling each: a second, differently-cased copy would be joined into "web, web".
    expect(Object.keys(headers).filter((k) => k.toLowerCase().startsWith("x-client"))).toEqual(Object.keys(SIGNAL));
  });

  it("on an unauthenticated request", async () => {
    fetchMock.mockResolvedValue(resp(200, { demo_enabled: false }));
    await api.instanceInfo();
    expect(sentHeaders(0)).toMatchObject(SIGNAL);
    expect(sentHeaders(0).authorization).toBeUndefined();
  });

  it("on an upload", async () => {
    fetchMock.mockResolvedValue(resp(200, {}));
    await api.transcribeAudio("fam", new Blob(["audio"]), "hint");
    expect(sentHeaders(0)).toMatchObject(SIGNAL);
  });

  it("on the assistant stream", async () => {
    fetchMock.mockResolvedValue(resp(500, { detail: "down" }));
    await assistantChatStream("fam", { message: "hi" } as never, () => {}).catch(() => {});
    expect(sentHeaders(0)).toMatchObject(SIGNAL);
  });

  it("on a public capability open, with nothing else identifying", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ handle: "h", expires_at: "2099-01-01T00:00:00Z" }), { status: 200, headers: { "content-type": "application/json" } }));
    await openPost("/capabilities/open", { purpose: "invite", token: "t" }, new AbortController().signal);
    expect(sentHeaders(0)).toEqual({ "Content-Type": "application/json", Accept: "application/json", ...SIGNAL });
  });

  it("is the same for two different signed-in users", async () => {
    fetchMock.mockResolvedValue(resp(200, { id: "u1" }));
    await api.me();
    await saveTokens({ access_token: "tok-B", refresh_token: "ref-B", token_type: "bearer" });
    await api.me();
    const pick = (h: Record<string, string>) => Object.fromEntries(Object.keys(SIGNAL).map((k) => [k, h[k]]));
    expect(pick(sentHeaders(1))).toEqual(pick(sentHeaders(0)));
    expect(pick(sentHeaders(0))).toEqual(SIGNAL);
  });
});

describe("426 client_upgrade_required", () => {
  it("raises Update required and rejects as an ordinary ApiError; the session and storage are untouched", async () => {
    localStorage.setItem(WORKOUT_DRAFT_KEY, "draft");
    sessionStorage.setItem("kept", "1");
    deviceId(); // the install id is minted on first use, 426 or not
    const before = { local: JSON.stringify(localStorage), session: JSON.stringify(sessionStorage), owner: sessionIdentity(), token: storedSession()?.access_token };
    let cleared = 0;
    const onClear = () => { cleared++; };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, onClear);
    fetchMock.mockResolvedValue(upgrade426());
    try {
      const error = await api.me().catch((e: unknown) => e);
      expect(error).toBeInstanceOf(ApiError);
      expect(error).toMatchObject({ status: 426, message: "Update to continue.", isApiResponse: true });
      expect(isSessionRejected(error)).toBe(false);
    } finally {
      window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, onClear);
    }
    expect(upgradeRequired()).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1); // no refresh, no retry
    expect(hasSession()).toBe(true);
    expect(cleared).toBe(0);
    expect({ local: JSON.stringify(localStorage), session: JSON.stringify(sessionStorage), owner: sessionIdentity(), token: storedSession()?.access_token }).toEqual(before);
  });

  it("is raised from a signed-out request (login) and an upload too", async () => {
    fetchMock.mockResolvedValue(upgrade426());
    await expect(api.transcribeAudio("fam", new Blob(["audio"]), "hint")).rejects.toMatchObject({ status: 426 });
    expect(upgradeRequired()).toBe(true);
    clearUpgradeRequired();
    await expect(api.instanceInfo()).rejects.toMatchObject({ status: 426 });
    expect(upgradeRequired()).toBe(true);
    expect(hasSession()).toBe(true);
  });

  it.each([
    ["a non-JSON 426", () => resp(426, undefined, "text/html")],
    ["a 426 with another code", () => resp(426, { detail: { code: "something_else", message: "No" } })],
    ["a 426 with a string detail", () => resp(426, { detail: "client_upgrade_required" })],
    ["the code under a 400", () => resp(400, { detail: { code: "client_upgrade_required", message: "No" } })],
  ])("%s is an ordinary error and sets nothing", async (_name, response) => {
    fetchMock.mockResolvedValue(response());
    await expect(api.me()).rejects.toBeInstanceOf(ApiError);
    expect(upgradeRequired()).toBe(false);
    expect(hasSession()).toBe(true);
  });

  it("during the token refresh keeps the session: deferred like an unreachable server, never a rejection", async () => {
    localStorage.setItem(WORKOUT_DRAFT_KEY, "draft");
    const owner = sessionIdentity();
    fetchMock
      .mockResolvedValueOnce(resp(401, { detail: "expired" })) // GET /me
      .mockResolvedValueOnce(upgrade426()); // POST /auth/refresh
    const error = await api.me().catch((e: unknown) => e);
    expect(error).toBeInstanceOf(NetworkError);
    expect(isSessionRejected(error)).toBe(false);
    expect(String(fetchMock.mock.calls[1][0])).toContain("/auth/refresh");
    expect(hasSession()).toBe(true);
    expect(storedSession()?.access_token).toBe("tok-A");
    expect(sessionIdentity()).toBe(owner);
    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).toBe("draft");
  });
});

describe("serverRequiresOpaque: a mode this build does not know", () => {
  const epoch = (tno_mode: unknown) => resp(200, { epoch: {}, tno_mode, recovery_escrow_enabled: false, pub_recovery: null });

  it.each(["strict", "ENFORCE", "", null, 1])("%j refuses, raises Update required and sends nothing further", async (mode) => {
    fetchMock.mockResolvedValue(epoch(mode));
    await expect(serverRequiresOpaque()).rejects.toThrow(SERVER_NEEDS_NEWER_APP);
    expect(upgradeRequired()).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String(fetchMock.mock.calls[0][0])).toContain("/auth/vault-epoch");
    expect(hasSession()).toBe(true);
  });

  it("still reads the two known modes, and a server that predates the endpoint", async () => {
    fetchMock.mockResolvedValueOnce(epoch("compat"));
    expect(await serverRequiresOpaque()).toBe(false);
    fetchMock.mockResolvedValueOnce(epoch("enforce"));
    expect(await serverRequiresOpaque()).toBe(true);
    fetchMock.mockResolvedValueOnce(resp(404, { detail: "Not Found" }));
    expect(await serverRequiresOpaque()).toBe(false);
    expect(upgradeRequired()).toBe(false);
  });
});
