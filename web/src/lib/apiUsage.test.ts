import { expect, it } from "vitest";
import { apiUsageSummary, API_USAGE_NOTE, API_USAGE_REFRESH_MS } from "./apiUsage";

it.each([
  [0, 0, "No requests yet"],
  [1, 0, "1 request in the last 30 days"],
  [42, 2, "42 requests in the last 30 days · 2 errors"],
  [2, 1, "2 requests in the last 30 days · 1 error"],
] as const)("summarizes %i requests / %i errors", (requests, errors, expected) => {
  expect(apiUsageSummary(requests, errors)).toBe(expected);
});

it("pins the native refresh and last-use copy twins", () => {
  expect(API_USAGE_REFRESH_MS).toBe(30_000);
  expect(API_USAGE_NOTE).toBe("Refreshes every 30 seconds while open. Last-used times are rounded to the latest recorded use and can lag activity by up to a minute.");
});
