import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
// Drives the real hub api methods against a stubbed fetch: the path encoding of VIRTUAL hub ids
// (`r:<record>:<n>`) and the report-link fields are exactly what a mocked harness can't see.
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api } from "@/lib/api";

const BASE = "/api";
const VIRTUAL = "r:0a0b0101-0000-4000-8000-000000000101:0";
const ENCODED = "r%3A0a0b0101-0000-4000-8000-000000000101%3A0";

function resp(status: number, body?: unknown) {
  return { ok: status >= 200 && status < 300, status, statusText: "S", json: async () => body } as unknown as Response;
}

const fetchMock = vi.fn();

beforeEach(async () => {
  localStorage.clear();
  await saveTokens({ access_token: "tok", refresh_token: "ref", token_type: "bearer" });
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

const call = (i = 0) => fetchMock.mock.calls[i] as [string, RequestInit];

describe("hub api", () => {
  it("encodes a virtual hub id in every hub path", async () => {
    fetchMock.mockResolvedValue(resp(200, {}));
    await api.getHub("fam", VIRTUAL);
    await api.getHubSharePreview("fam", VIRTUAL);
    await api.deleteHub("fam", VIRTUAL);
    expect(call(0)[0]).toBe(`${BASE}/families/fam/hubs/${ENCODED}`);
    expect(call(1)[0]).toBe(`${BASE}/families/fam/hubs/${ENCODED}/share-preview`);
    expect(call(2)[0]).toBe(`${BASE}/families/fam/hubs/${ENCODED}`);
    expect(call(2)[1].method).toBe("DELETE");
  });

  it("hides and unhides through one call", async () => {
    fetchMock.mockResolvedValue(resp(200, {}));
    await api.setHubHidden("fam", VIRTUAL, true);
    await api.setHubHidden("fam", VIRTUAL, false);
    expect(call(0)[0]).toBe(`${BASE}/families/fam/hubs/${ENCODED}/hide`);
    expect(call(1)[0]).toBe(`${BASE}/families/fam/hubs/${ENCODED}/unhide`);
    expect(call(1)[1].method).toBe("POST");
  });

  it("posts hub-data as a read carrying the draft tiles, window and zone", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { tiles: [] }));
    const tiles = [{ id: "t1", kind: "note", text: "hi" }];
    await api.getHubData("fam", "mem", {
      tiles: tiles as never,
      window: { preset: "30d", start: null, end: null },
      tz: "Europe/Zurich",
      egress: false,
    });
    const [url, init] = call();
    expect(url).toBe(`${BASE}/families/fam/members/mem/hub-data`);
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({
      tiles,
      window: { preset: "30d", start: null, end: null },
      tz: "Europe/Zurich",
      egress: false,
    });
  });

  it("asks for egress mode when printing (the share link's planner, no report parameter)", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { tiles: [] }));
    await api.getHubData("fam", "mem", { hub_id: VIRTUAL, window: { preset: "all", start: null, end: null }, tz: null, egress: true });
    expect(JSON.parse(String(call()[1].body))).toMatchObject({ hub_id: VIRTUAL, egress: true });
  });

  it("mints a hub-only report link (sections [] — the server ignores them for a hub)", async () => {
    fetchMock.mockResolvedValueOnce(resp(200, { id: "l1" }));
    await api.createReportLink("fam", "mem", {
      sections: [],
      expires_in_days: 14,
      hub_ref: VIRTUAL,
      window_days: null,
    });
    expect(JSON.parse(String(call()[1].body))).toMatchObject({ hub_ref: VIRTUAL, window_days: null, sections: [] });
  });
});
