import {QueryClient, QueryClientProvider} from "@tanstack/react-query";
import {cleanup, render, waitFor} from "@testing-library/react";
import {afterEach, expect, it, vi} from "vitest";
import {setUserTimeZone} from "@/lib/utils";
import {ReadinessCard} from "./ReadinessCard";
afterEach(() => {cleanup(); setUserTimeZone(undefined); vi.useRealTimers(); vi.restoreAllMocks();});
it("retains readiness's intentional UTC day inputs under an account zone", async () => {
  vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  setUserTimeZone("Asia/Kathmandu");
  const urls: URL[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const url = new URL(String(input), "http://localhost"); urls.push(url);
    return new Response("[]", {headers: {"content-type": "application/json"}});
  });
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={qc}><ReadinessCard familyId="f1" memberId="m1" /></QueryClientProvider>);
  await waitFor(() => expect(urls.filter(u => u.pathname.endsWith("/measurements"))).toHaveLength(2));
  for (const u of urls.filter(u => u.pathname.endsWith("/measurements"))) {
    expect(u.searchParams.get("start")).toBe("2026-09-16T00:00:00.000Z");
    expect(u.searchParams.get("tz")).toBe("UTC");
  }
  expect(urls.find(u => u.pathname.endsWith("/sleep-entries"))?.searchParams.get("start")).toBe("2026-09-16");
});
