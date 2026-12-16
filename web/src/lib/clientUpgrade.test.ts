import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderHook, act } from "@testing-library/react";
import {
  checkClientPolicy,
  clearUpgradeRequired,
  markUpgradeRequired,
  readBelowFloor,
  signalFetch,
  upgradeRequired,
} from "./clientUpgrade";
import { CLIENT_CAPABILITIES, CLIENT_VERSION, clientSignalHeaders } from "./clientSignal";
import { useUpgradeRequired } from "./useUpgradeRequired";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const refused = () => json({ detail: { code: "client_upgrade_required", message: "x", minimum_version: "9" } }, 426);
const fetchMock = vi.fn();

beforeEach(() => {
  clearUpgradeRequired();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  clearUpgradeRequired();
});

describe("update-required store", () => {
  it("publishes mark and clear to React", () => {
    const { result } = renderHook(() => useUpgradeRequired());
    expect(result.current).toBe(false);
    act(() => markUpgradeRequired());
    expect(result.current).toBe(true);
    act(() => clearUpgradeRequired());
    expect(result.current).toBe(false);
  });

  it("lives in memory only: marking writes nothing to any storage", () => {
    localStorage.setItem("kept", "1");
    sessionStorage.setItem("kept", "1");
    const before = [JSON.stringify(localStorage), JSON.stringify(sessionStorage), document.cookie];
    markUpgradeRequired();
    expect([JSON.stringify(localStorage), JSON.stringify(sessionStorage), document.cookie]).toEqual(before);
  });
});

describe("signalFetch", () => {
  it("adds the three build-constant headers and keeps the caller's own", async () => {
    fetchMock.mockResolvedValue(json({}));
    await signalFetch()("/api/x", { method: "POST", headers: { "content-type": "application/json" } });
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(init.method).toBe("POST");
    expect(init.headers).toEqual({ "content-type": "application/json", ...clientSignalHeaders() });
  });

  it.each([
    ["a Headers object", new Headers({ "x-kept": "1" })],
    ["a list of pairs", [["x-kept", "1"]] as [string, string][]],
  ])("keeps the caller's headers given as %s", async (_label, headers) => {
    fetchMock.mockResolvedValue(json({}));
    await signalFetch()("/api/x", { headers });
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(init.headers).toEqual({ "x-kept": "1", ...clientSignalHeaders() });
  });

  it("raises the state on DossierMD's own 426 and hands the response back unread", async () => {
    fetchMock.mockResolvedValue(refused());
    const res = await signalFetch()("/api/x");
    expect(upgradeRequired()).toBe(true);
    expect(res.status).toBe(426);
    expect((await res.json()).detail.code).toBe("client_upgrade_required");
  });

  it.each([
    ["another code", () => json({ detail: { code: "something_else" } }, 426)],
    ["a string detail", () => json({ detail: "client_upgrade_required" }, 426)],
    ["a proxy's HTML 426", () => new Response('{"detail":{"code":"client_upgrade_required"}}', { status: 426, headers: { "content-type": "text/html" } })],
    ["a JSON content type over a body that is not JSON", () => new Response("Upgrade Required", { status: 426, headers: { "content-type": "application/json" } })],
    ["the code under another status", () => json({ detail: { code: "client_upgrade_required" } }, 400)],
  ])("ignores %s", async (_name, response) => {
    fetchMock.mockResolvedValue(response());
    await signalFetch()("/api/x");
    expect(upgradeRequired()).toBe(false);
  });
});

describe("the public policy read", () => {
  const policy = (web: unknown) => json({ minimum_versions: { web, android: null, ios: null } });

  it("asks without credentials and with nothing but the build constants", async () => {
    fetchMock.mockResolvedValue(policy(null));
    localStorage.setItem("mm-device-id", "device-1");
    expect(await readBelowFloor()).toBe(false);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/client-policy");
    expect(init.credentials).toBe("omit");
    expect(init.method).toBeUndefined();
    expect(init.headers).toEqual({ Accept: "application/json", ...clientSignalHeaders() });
    expect(clientSignalHeaders()).toEqual({
      "X-Client": "web", "X-Client-Version": CLIENT_VERSION, "X-Client-Capabilities": CLIENT_CAPABILITIES.join(","),
    });
  });

  it("marks update required when this build is under the floor", async () => {
    fetchMock.mockResolvedValue(policy("999.0"));
    await checkClientPolicy();
    expect(upgradeRequired()).toBe(true);
  });

  it.each([
    ["no floor", () => Promise.resolve(policy(null))],
    ["a floor this build meets", () => Promise.resolve(policy("0.0.1"))],
    ["an unreadable floor", () => Promise.resolve(policy("soon"))],
    ["an older server's 404", () => Promise.resolve(json({ detail: "Not Found" }, 404))],
    ["a 426 on the policy itself", () => Promise.resolve(json({ detail: { code: "client_upgrade_required" } }, 426))],
    ["a 500", () => Promise.resolve(json({ minimum_versions: { web: "999" } }, 500))],
    ["a portal page", () => Promise.resolve(new Response("<html>", { status: 200, headers: { "content-type": "text/html" } }))],
    ["broken JSON", () => Promise.resolve(new Response("{", { status: 200, headers: { "content-type": "application/json" } }))],
    ["a JSON null", () => Promise.resolve(json(null))],
    ["no network", () => Promise.reject(new TypeError("Failed to fetch"))],
  ])("does nothing on %s", async (_name, answer) => {
    fetchMock.mockImplementation(answer);
    await expect(checkClientPolicy()).resolves.toBeUndefined();
    expect(upgradeRequired()).toBe(false);
  });

  it("tells a failed read (null) from an answered one", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    expect(await readBelowFloor()).toBeNull();
    fetchMock.mockResolvedValueOnce(policy("999.0"));
    expect(await readBelowFloor()).toBe(true);
  });
});
