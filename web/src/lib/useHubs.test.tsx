import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import type { HubData } from "@/lib/hubTypes";
import type { HubDataSource } from "./useHubs";
import { hubKeys, hubDataSourceKey, useHubData } from "./useHubs";

vi.mock("@/lib/api", async (original) => original<typeof import("@/lib/api")>());
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const initial = { family: "f", member: "alice", source: { hubId: "a" } as HubDataSource, egress: false, window: "30d" };
const answer = { tiles: [{ tile_id: "t1", stat: { value: 82, unit: "kg" } }] };
function mount() {
  vi.spyOn(api, "getHubData").mockImplementation(() => new Promise(() => {}));
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
  qc.setQueryData(hubKeys.data("f", "alice", "hub:a", "30d"), answer);
  return renderHook((p: typeof initial) => useHubData(p.family, p.member, p.source, { preset: p.window as "30d", start: null, end: null }, p.egress), {
    initialProps: initial,
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
}
it("retains data only while changing the window on the same source", () => {
  const { result, rerender } = mount();
  rerender({ ...initial, window: "90d" });
  expect(result.current.data).toBe(answer);
  expect(result.current.isPlaceholderData).toBe(true);
});
it.each([
  { family: "another" }, { member: "bob" }, { source: { hubId: "b" } },
  { source: { tiles: [] } }, { egress: true },
])("clears previous patient values when the context changes: %j", (change) => {
  const { result, rerender } = mount();
  rerender({ ...initial, ...change });
  expect(result.current.data).toBeUndefined();
  expect(result.current.isPlaceholderData).toBe(false);
});
it("separates egress cache keys", () => {
  expect(hubDataSourceKey(initial.source, true)).toBe("egress:hub:a");
});

it.each([false, true])("discards denied resolver data across retries and remounts (egress=%s)", async (egress) => {
  const window = { preset: "30d" as const, start: null, end: null };
  const data: HubData = {
    window: { start: "2026-10-01T00:00:00Z", end: "2026-10-16T12:00:00Z" },
    tz: "UTC", generated_at: "2026-10-16T12:00:00Z", tiles: [],
  };
  const read = vi.spyOn(api, "getHubData").mockResolvedValue(data);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  const useRead = () => ({ ...useHubData("f", "alice", initial.source, window, egress) });
  const first = renderHook(useRead, { wrapper });
  await waitFor(() => expect(first.result.current.data).toEqual(data));
  read.mockRejectedValue(new ApiError(503, "unavailable"));
  await act(async () => { await first.result.current.refetch(); });
  await waitFor(() => expect(first.result.current.isError).toBe(true));
  expect(first.result.current.data).toEqual(data);
  read.mockRejectedValue(new ApiError(403, "forbidden"));
  await act(async () => { await first.result.current.refetch(); });
  await waitFor(() => expect(first.result.current.data).toBeUndefined());
  first.unmount();
  read.mockRejectedValue(new ApiError(503, "unavailable"));
  const second = renderHook(useRead, { wrapper });
  await waitFor(() => expect(second.result.current.isFetching).toBe(false));
  expect(second.result.current.error).toMatchObject({ status: 403 });
  expect(second.result.current.data).toBeUndefined();
  expect(qc.getQueryData(hubKeys.data("f", "alice", hubDataSourceKey(initial.source, egress), "30d"))).toBeUndefined();
  read.mockResolvedValue({ ...data, generated_at: "2026-10-16T12:01:00Z" });
  await act(async () => { await second.result.current.refetch(); });
  await waitFor(() => expect(second.result.current.data?.generated_at).toBe("2026-10-16T12:01:00Z"));
  expect(second.result.current.isError).toBe(false);
});

it("cannot restore denied data by cancelling an automatic retry", async () => {
  const read = vi.spyOn(api, "getHubData").mockResolvedValue({
    window: { start: "2026-10-01T00:00:00Z", end: "2026-10-16T12:00:00Z" },
    tz: "UTC", generated_at: "2026-10-16T12:00:00Z", tiles: [],
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: true, retryDelay: 60_000, gcTime: Infinity } } });
  const { result } = renderHook(() => ({ ...useHubData("f", "alice", initial.source, { preset: "30d" }) }), {
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
  await waitFor(() => expect(result.current.isSuccess).toBe(true));
  read.mockRejectedValue(new ApiError(403, "forbidden"));
  act(() => { void result.current.refetch(); });
  await waitFor(() => expect(result.current.failureReason).toMatchObject({ status: 403 }));
  await act(async () => { await qc.cancelQueries({ queryKey: ["hub-data"] }); });
  await waitFor(() => expect(result.current.isFetching).toBe(false));
  expect(result.current.data).toBeUndefined();
});

const clinicalData: HubData = {
  window: { start: "2026-10-01T00:00:00Z", end: "2026-10-16T12:00:00Z" },
  tz: "UTC", generated_at: "2026-10-16T12:00:00Z",
  tiles: [{ tile_id: "t1", kind: "stat", status: "ok",
    window: { start: "2026-10-01T00:00:00Z", end: "2026-10-16T12:00:00Z" },
    stat: { stat: "latest", value: 82, unit: "kg", n: 1 } }],
};

it.each([
  [false, 401], [false, 403], [true, 401], [true, 403],
] as const)("quarantines every window after 30D success → 90D %s/%s → 30D failure", async (egress, status) => {
  const read = vi.spyOn(api, "getHubData").mockResolvedValue(clinicalData);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  const useRead = (preset: "30d" | "90d") => ({ ...useHubData("f", "alice", initial.source, { preset }, egress) });
  const first = renderHook(useRead, { initialProps: "30d" as "30d" | "90d", wrapper });
  await waitFor(() => expect(first.result.current.data).toEqual(clinicalData));
  read.mockRejectedValue(new ApiError(status, "denied"));
  first.rerender("90d");
  await waitFor(() => expect(first.result.current.error).toMatchObject({ status }));

  read.mockRejectedValue(new ApiError(503, "unavailable"));
  first.rerender("30d");
  await waitFor(() => expect(first.result.current.isFetching).toBe(false));
  expect(first.result.current.data).toBeUndefined();
  expect(first.result.current.error).toMatchObject({ status });
  expect(qc.getQueryData(hubKeys.data("f", "alice", hubDataSourceKey(initial.source, egress), "30d"))).toBeUndefined();

  // Pending retry and cancellation cannot resurrect a pre-denial data/revert snapshot.
  let rejectRetry!: (error: Error) => void;
  read.mockImplementation(() => new Promise((_resolve, reject) => { rejectRetry = reject; }));
  act(() => { void first.result.current.refetch(); });
  await waitFor(() => expect(first.result.current.isFetching).toBe(true));
  expect(first.result.current.data).toBeUndefined();
  expect(first.result.current.error).toMatchObject({ status });
  await act(async () => { await qc.cancelQueries({ queryKey: ["hub-data"] }); });
  expect(first.result.current.data).toBeUndefined();
  expect(first.result.current.error).toMatchObject({ status });
  await act(async () => { rejectRetry(new TypeError("network unavailable")); });
  first.unmount();

  read.mockRejectedValue(new TypeError("network unavailable"));
  const second = renderHook(useRead, { initialProps: "30d" as "30d" | "90d", wrapper });
  await waitFor(() => expect(second.result.current.isFetching).toBe(false));
  expect(second.result.current.data).toBeUndefined();
  expect(second.result.current.error).toMatchObject({ status });
  const fresh = { ...clinicalData, generated_at: "2026-10-16T12:01:00Z" };
  read.mockResolvedValue(fresh);
  await act(async () => { await second.result.current.refetch(); });
  await waitFor(() => expect(second.result.current.data).toEqual(fresh));
  expect(second.result.current.isSuccess).toBe(true);
  expect(second.result.current.error).toBeNull();
});

it.each([false, true])("never revives the previous window's placeholder during a denied-window retry (egress=%s)", async (egress) => {
  const read = vi.spyOn(api, "getHubData").mockResolvedValue(clinicalData);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  const { result, rerender } = renderHook((preset: "30d" | "90d") => ({
    ...useHubData("f", "alice", initial.source, { preset }, egress),
  }), {
    initialProps: "30d" as "30d" | "90d",
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
  await waitFor(() => expect(result.current.data).toEqual(clinicalData));
  read.mockRejectedValue(new ApiError(403, "denied"));
  rerender("90d");
  await waitFor(() => expect(result.current.error).toMatchObject({ status: 403 }));
  let reject!: (error: Error) => void;
  read.mockImplementation(() => new Promise((_resolve, no) => { reject = no; }));
  act(() => { void result.current.refetch(); });
  await waitFor(() => expect(result.current.isFetching).toBe(true));
  expect(result.current.data).toBeUndefined();
  expect(result.current.isPlaceholderData).toBe(false);
  expect(result.current.error).toMatchObject({ status: 403 });
  await act(async () => { reject(new ApiError(503, "unavailable")); });
  await waitFor(() => expect(result.current.isFetching).toBe(false));
  expect(result.current.data).toBeUndefined();
  expect(result.current.error).toMatchObject({ status: 403 });
});

it("quarantines live, draft and egress observers together and ignores pre-denial in-flight success", async () => {
  let resolveOld!: (data: HubData) => void;
  const read = vi.spyOn(api, "getHubData").mockResolvedValue(clinicalData);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => ({
    live: { ...useHubData("f", "alice", initial.source, { preset: "30d" }) },
    print: { ...useHubData("f", "alice", initial.source, { preset: "90d" }, true) },
    draft: { ...useHubData("f", "alice", { tiles: [] }, { preset: "30d" }) },
    other: { ...useHubData("f", "bob", initial.source, { preset: "30d" }) },
  }), { wrapper });
  await waitFor(() => expect(result.current.draft.data).toEqual(clinicalData));
  await waitFor(() => expect(result.current.other.data).toEqual(clinicalData));
  read.mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }));
  act(() => { void result.current.print.refetch(); });
  await waitFor(() => expect(result.current.print.isFetching).toBe(true));
  read.mockRejectedValue(new ApiError(403, "denied"));
  await act(async () => { await result.current.live.refetch(); });
  await waitFor(() => expect(result.current.live.error).toMatchObject({ status: 403 }));
  for (const view of [result.current.live, result.current.print, result.current.draft]) {
    expect(view.data).toBeUndefined();
    expect(view.isSuccess).toBe(false);
    expect(view.error).toMatchObject({ status: 403 });
  }
  expect(result.current.other.data).toEqual(clinicalData);
  await act(async () => { resolveOld(clinicalData); });
  expect(result.current.print.data).toBeUndefined();
  expect(result.current.live.error).toMatchObject({ status: 403 });
  read.mockResolvedValue({ ...clinicalData, generated_at: "2026-10-16T12:01:00Z" });
  await act(async () => { await result.current.live.refetch(); });
  await waitFor(() => expect(result.current.live.isSuccess).toBe(true));
  // Recovery grants fresh reads; it does not restore the old print/draft snapshots.
  expect(result.current.print.data).toBeUndefined();
  expect(result.current.draft.data).toBeUndefined();
});
