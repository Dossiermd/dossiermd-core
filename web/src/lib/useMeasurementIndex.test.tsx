import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { measurementReadsKey } from "@/lib/tileSeries";
import type { Measurement, MeasurementDaily, MeasurementDailyResponse } from "@/lib/types";
import { useMeasurementIndex, useMeasurementReads } from "@/lib/useMeasurementIndex";

const FAM = "fam";
const MEM = "mem";
const today = new Date().toISOString().slice(0, 10);

const covered = { complete: true, rebuilding: false, truncated: false } as MeasurementDailyResponse["coverage"];
const bucket = (metric: string, over: Partial<MeasurementDaily> = {}) => ({
  member_id: MEM, metric_type: metric, custom_metric: null, day: today, grain: "day", hour: -1, count: 2000,
  n_total: 2000, excluded_unconvertible: 0, mean: 5, min: 4, max: 6, total: 1, unit: "kg", mixed_units: false, ...over,
}) as MeasurementDaily;
const reading = (id: string, metric: string, over: Partial<Measurement> = {}) => ({
  id, member_id: MEM, metric_type: metric, custom_metric: null, value: 5, unit: "kg", measured_at: `${today}T08:00:00Z`, ...over,
}) as Measurement;

function mount({ days, coverage = covered, latest, raw = [] }: {
  days: MeasurementDaily[];
  coverage?: MeasurementDailyResponse["coverage"];
  latest: Measurement[] | Error;
  raw?: Measurement[] | Error;
}) {
  vi.spyOn(api, "getMeasurementsDaily").mockResolvedValue({ coverage, days } as MeasurementDailyResponse);
  const listLatest = vi.spyOn(api, "listLatestMeasurements");
  if (latest instanceof Error) listLatest.mockRejectedValue(latest);
  else listLatest.mockResolvedValue(latest);
  const listRaw = vi.spyOn(api, "listMeasurements");
  if (raw instanceof Error) listRaw.mockRejectedValue(raw);
  else listRaw.mockResolvedValue(raw);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => useMeasurementIndex(FAM, MEM), { wrapper });
  return { qc, result, listRaw, listLatest };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("useMeasurementIndex", () => {
  it("answers a dense history from the newest readings, without the 90-day raw read", async () => {
    const glucose = reading("g", "blood_glucose");
    const weight = reading("w", "weight", { measured_at: `${today}T09:00:00Z` });
    const { result, listRaw } = mount({
      days: [bucket("blood_glucose"), bucket("weight", { day: "2026-01-01", count: 1, n_total: 1 })],
      latest: [glucose, weight],
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    // In the order the series were first logged, as the raw rows list them.
    expect(result.current.data).toEqual([weight, glucose]);
    expect(result.current.newestOnly).toBe(true);
    expect(listRaw).not.toHaveBeenCalled();
  });

  it.each([
    ["a sparse history", { days: [bucket("weight", { count: 3, n_total: 3 })], latest: [] }],
    ["an unbuilt cache", { days: [], coverage: { ...covered, complete: false }, latest: [] }],
    ["an excluded body measurement", { days: [bucket("weight", { excluded_unconvertible: 1 })], latest: [reading("w", "weight")] }],
    ["a series the newest readings lack", { days: [bucket("weight"), bucket("heart_rate")], latest: [reading("w", "weight")] }],
    ["a custom series that became a built-in metric", { days: [bucket("other", { custom_metric: "hrv" })],
      latest: [reading("h", "other", { custom_metric: "hrv" })] }],
    ["refused newest readings", { days: [bucket("weight")], latest: new Error("refused") }],
  ])("keeps the raw read for %s", async (_name, reads) => {
    const raw = [reading("r1", "weight"), reading("r2", "weight")];
    const { result, listRaw } = mount({ ...reads, raw });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual(raw);
    expect(result.current.newestOnly).toBe(false);
    expect(listRaw).toHaveBeenCalledTimes(1);
  });

  it("shows a failed raw read as failed, never the newest readings as the whole history", async () => {
    const { qc, result, listRaw } = mount({
      days: [bucket("weight", { excluded_unconvertible: 1 })],
      latest: [reading("w", "weight")],
      raw: new Error("failed"),
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(listRaw).toHaveBeenCalled();
    expect(result.current.data).toBeUndefined();
    // The tiles beside it need no raw rows, so they keep theirs.
    expect(qc.getQueryData(measurementReadsKey(FAM, MEM, true))).toMatchObject({ latest: [reading("w", "weight")], raw: null });
  });

  it("keeps every series when only the newest 50 rows answer a refresh", async () => {
    const latest = [reading("w", "weight"), reading("h", "heart_rate")];
    const { qc, result, listRaw, listLatest } = mount({ days: [bucket("weight"), bucket("heart_rate")], latest });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    listLatest.mockRejectedValue(new Error("refused"));
    listRaw.mockResolvedValue(Array.from({ length: 50 }, (_, i) => reading(`h${i}`, "heart_rate")));
    await qc.invalidateQueries({ queryKey: ["measurements", FAM] });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.data).toEqual(latest);
  });

  it("changes nothing on screen until a write's refresh has every answer", async () => {
    const glucose = reading("g", "blood_glucose");
    const { qc, result, listRaw, listLatest } = mount({
      days: [bucket("blood_glucose"), bucket("weight", { count: 1, n_total: 1 })],
      latest: [glucose, reading("w", "weight")],
    });
    await waitFor(() => expect(result.current.data).toHaveLength(2));

    let land = (_: Measurement[]) => {};
    vi.mocked(api.getMeasurementsDaily).mockResolvedValue({ coverage: covered, days: [bucket("blood_glucose")] } as MeasurementDailyResponse);
    listLatest.mockReturnValue(new Promise((resolve) => { land = resolve; }));
    void qc.invalidateQueries({ queryKey: ["measurements", FAM] });
    await waitFor(() => expect(listLatest).toHaveBeenCalledTimes(2));
    expect(result.current.data).toHaveLength(2);
    expect(result.current.isSuccess).toBe(true);
    land([glucose]);
    await waitFor(() => expect(result.current.data).toEqual([glucose]));
    expect(listRaw).not.toHaveBeenCalled();
  });

  it("keeps the held rows when a refresh of its reads fails", async () => {
    const glucose = reading("g", "blood_glucose");
    const { qc, result, listRaw, listLatest } = mount({ days: [bucket("blood_glucose")], latest: [glucose] });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    vi.mocked(api.getMeasurementsDaily).mockRejectedValue(new Error("offline"));
    listLatest.mockRejectedValue(new Error("offline"));
    listRaw.mockRejectedValue(new Error("offline"));
    await qc.invalidateQueries({ queryKey: ["measurements", FAM] });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.data).toEqual([glucose]);
  });

  it("names the series from the newest readings when the 90-day read is refused as too large", async () => {
    const { result, listRaw } = mount({ days: [], coverage: { ...covered, complete: false }, latest: [] });
    const newest = [reading("n", "heart_rate")];
    listRaw.mockImplementation(async (_family, params) => {
      if (params?.limit === 50) return newest;
      throw Object.assign(new Error("too large"), { status: 422, detail: { code: "raw_window_too_large" } });
    });

    await waitFor(() => expect(result.current.data).toEqual(newest));
    expect(result.current).toMatchObject({ isSuccess: true, isError: false, newestOnly: false });
  });

  it("keeps the newest readings when the raw read falls back to fewer series", async () => {
    const latest = [reading("w", "weight"), reading("h", "heart_rate")];
    const { result, listRaw } = mount({
      days: [bucket("weight", { excluded_unconvertible: 1 }), bucket("heart_rate")],
      latest,
      raw: Array.from({ length: 50 }, (_, i) => reading(`h${i}`, "heart_rate")),
    });

    await waitFor(() => expect(listRaw).toHaveBeenCalled());
    await waitFor(() => expect(result.current).toMatchObject({ data: latest, newestOnly: true, isSuccess: true }));
  });
});

describe("useMeasurementReads for tiles alone", () => {
  function mountTiles(latest: Measurement[] | Error, daily: Partial<MeasurementDailyResponse> = {}) {
    vi.spyOn(api, "getMeasurementsDaily").mockResolvedValue({ coverage: covered, days: [bucket("weight")], ...daily } as MeasurementDailyResponse);
    const listLatest = vi.spyOn(api, "listLatestMeasurements");
    if (latest instanceof Error) listLatest.mockRejectedValue(latest);
    else listLatest.mockResolvedValue(latest);
    const listRaw = vi.spyOn(api, "listMeasurements").mockResolvedValue([]);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
    const { result } = renderHook(() => useMeasurementReads(FAM, MEM, false), { wrapper });
    return { qc, result, listRaw, listLatest };
  }

  it("never answers refused newest readings with the raw read", async () => {
    const { result, listRaw } = mountTiles(new Error("refused"));
    await waitFor(() => expect(result.current.data).toEqual({ days: [bucket("weight")], latest: null, raw: null }));
    expect(listRaw).not.toHaveBeenCalled();
  });

  it("keeps the held figures when a refresh of the newest readings is refused", async () => {
    const { qc, result, listLatest } = mountTiles([reading("w", "weight")]);
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    listLatest.mockRejectedValue(new Error("refused"));
    await qc.invalidateQueries({ queryKey: ["measurements", FAM] });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.data?.latest).toEqual([reading("w", "weight")]);
  });

  it("keeps the figures a page read raw when Home's refresh is refused", async () => {
    const { qc, result, listLatest } = mountTiles(new Error("refused"));
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const held = { days: [bucket("weight")], latest: null, raw: [reading("w", "weight")] };
    qc.setQueryData(measurementReadsKey(FAM, MEM, false), held);
    await qc.invalidateQueries({ queryKey: ["measurements", FAM] });
    expect(listLatest).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.data).toEqual(held);
  });

  it("reads raw, and skips the newest readings, while the cache is incomplete", async () => {
    const { result, listRaw, listLatest } = mountTiles([], { coverage: { ...covered, complete: false } });
    await waitFor(() => expect(result.current.data).toEqual({ days: [], latest: null, raw: [] }));
    expect(listRaw).toHaveBeenCalledTimes(1);
    expect(listLatest).not.toHaveBeenCalled();
  });
});
