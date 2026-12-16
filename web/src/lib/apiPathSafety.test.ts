import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
// Route ids reached API paths unencoded. React Router turns `%2F` in a
// route param back into `/`, so `/documents/..%2Fmembers%2F<id>` handed DocumentPage the id
// `../members/<id>` and its Delete button sent `DELETE /families/{fid}/members/<id>`, an
// irreversible person erasure. These drive the real api methods against a stubbed fetch.
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, assertSafeApiPath, seg, UNSAFE_API_PATH } from "@/lib/api";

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

const calledUrl = (i = 0) => (fetchMock.mock.calls[i] as [string, RequestInit])[0];
// What the browser would actually request: the URL parser resolves dot segments.
const resolvedPath = (url: string) => new URL(url, "https://app.example").pathname;

describe("API path segments", () => {
  it("keeps a traversal id inside its own segment, so DELETE still targets the document", async () => {
    fetchMock.mockResolvedValue(resp(204));
    await api.deleteDocument("fam", "../members/victim");
    const url = calledUrl();
    expect(url).toBe("/api/families/fam/documents/..%2Fmembers%2Fvictim");
    expect(resolvedPath(url)).toBe("/api/families/fam/documents/..%2Fmembers%2Fvictim");
    expect((fetchMock.mock.calls[0] as [string, RequestInit])[1].method).toBe("DELETE");
  });

  it("does not let `?` or `#` in an id cut off the rest of the path", async () => {
    fetchMock.mockResolvedValue(resp(204));
    // Unencoded, `victim?` turned `/members/victim?/photo` into `DELETE /members/victim`.
    await api.deleteMemberPhoto("fam", "victim?");
    await api.deleteMemberPhoto("fam", "victim#");
    expect(resolvedPath(calledUrl(0))).toBe("/api/families/fam/members/victim%3F/photo");
    expect(resolvedPath(calledUrl(1))).toBe("/api/families/fam/members/victim%23/photo");
  });

  it("refuses a bare dot-segment id before any request is sent", async () => {
    await expect(api.deleteDocument("fam", "..")).rejects.toThrow(UNSAFE_API_PATH);
    await expect(api.deleteMember("fam", ".", {})).rejects.toThrow(UNSAFE_API_PATH);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("leaves real ids unchanged", async () => {
    fetchMock.mockResolvedValue(resp(204));
    const id = "0a0b0101-0000-4000-8000-000000000101";
    await api.deleteDocument("fam", id);
    expect(calledUrl()).toBe(`/api/families/fam/documents/${id}`);
  });
});

describe("seg", () => {
  it("encodes every character that could leave the segment", () => {
    expect(seg("a/b?c#d\\e")).toBe("a%2Fb%3Fc%23d%5Ce");
    expect(seg(42)).toBe("42");
  });

  it("passes a dot-segment id through for request to refuse", () => {
    expect(seg("..")).toBe("..");
    expect(() => assertSafeApiPath(`/families/f/documents/${seg("..")}`)).toThrow(UNSAFE_API_PATH);
    expect(() => assertSafeApiPath(`/families/f/documents/${seg("...")}`)).not.toThrow();
  });
});

describe("assertSafeApiPath", () => {
  it("refuses dot segments in every spelling, and backslashes", () => {
    for (const path of [
      "/families/f/documents/../members/m",
      "/families/f/./members",
      "/families/f/documents/%2e%2e/members/m",
      "/families/f/documents/.%2E/members/m",
      "/families/f/documents/%2E./members/m",
      "/families/f/documents/%2e",
      "/families/f/documents/..\\members\\m",
    ]) {
      expect(() => assertSafeApiPath(path), path).toThrow(UNSAFE_API_PATH);
    }
  });

  it("allows ordinary paths, and dots in the query string", () => {
    expect(() => assertSafeApiPath("/families/f/documents/abc.pdf")).not.toThrow();
    expect(() => assertSafeApiPath("/families/f/search?q=../x")).not.toThrow();
    expect(() => assertSafeApiPath("/families/f/members#..")).not.toThrow();
  });
});
