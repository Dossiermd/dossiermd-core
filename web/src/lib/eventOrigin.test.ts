import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { eventOrigin } from "./eventOrigin";

vi.unmock("@/lib/api"); // the real requests, not the harness's mocked writes

afterEach(() => vi.unstubAllGlobals());

it("sends this tab's id on writes only, in the form the server accepts", async () => {
  const sent: [string, string | undefined][] = [];
  vi.stubGlobal("fetch", vi.fn(async (_url: string, init?: RequestInit) => {
    sent.push([init?.method ?? "GET", (init?.headers as Record<string, string>)["X-Event-Origin"]]);
    return Response.json([]);
  }));
  await api.listMembers("f1");
  await api.deleteMeasurement("f1", "r1");
  await api.deleteMeasurement("f1", "r2");
  expect(eventOrigin()).toMatch(/^[0-9a-f]{32}$/);
  expect(sent).toEqual([["GET", undefined], ["DELETE", eventOrigin()], ["DELETE", eventOrigin()]]);
});
