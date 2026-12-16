import { describe, expect, it } from "vitest";
import { fetchUrl } from "./fetchUrl";

describe("fetchUrl", () => {
  const path = "/api/families/fam_test/measurements?limit=50&custom_metric=mood";
  const absolute = `https://api.example.test${path}`;

  it.each([
    ["relative string", path, window.location.origin],
    ["absolute string", absolute, "https://api.example.test"],
    ["URL", new URL(absolute), "https://api.example.test"],
    ["Request", new Request(absolute), "https://api.example.test"],
  ] as const)("captures a %s without changing its path or query", (_, input, origin) => {
    const url = fetchUrl(input);
    expect(url.origin).toBe(origin);
    expect(url.pathname).toBe("/api/families/fam_test/measurements");
    expect([...url.searchParams]).toEqual([["limit", "50"], ["custom_metric", "mood"]]);
  });
});
