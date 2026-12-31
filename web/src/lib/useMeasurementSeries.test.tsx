/**
 * The chart-series fetcher's routing, driven through its real queries against a stubbed fetch —
 * there was no test of this hook at all, so its coverage fallback shipped pinned only by hand.
 *
 * The essential case is sparse → raw promotion : a bucketed
 * window holding a handful of readings must come back as those READINGS over the window that was
 * counted, and a window one reading over the cap must stay bucketed with no raw request at all.
 */
import { type Query, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, isSessionRejected } from "@/lib/api";
import { fetchUrl } from "@/test/fetchUrl";
import {
  fallbackNote,
  RAW_ANALYTICS_DAYS,
  RAW_PROMOTE_MAX_READINGS,
  rawRefusedNote,
} from "@/lib/rollup";
import { measurementContains, measurementFetchBounds, clampMeasurementWindow, type TimeRangeSel } from "@/lib/timeRange";
import type { Measurement, MeasurementIndex } from "@/lib/types";
import { listMeasurementIndex, measurementIndexQuery, rawSeriesQuery, useMeasurementSeries } from "./useMeasurementSeries";
import measurementWindows from "../../../tests/fixtures/measurement_windows_v1.json";
import bucketPlans from "../../../tests/fixtures/measurement_bucket_plans_v1.json";

const FAM = "fam1";
const MEM = "mem1";

function reading(id: string, daysAgo: number, over: Partial<Measurement> = {}): Measurement {
  return {
    id,
    member_id: MEM,
    metric_type: "other",
    custom_metric: "mood",
    measured_at: new Date(Date.now() - daysAgo * 86_400_000).toISOString(),
    value: 4,
    value2: null,
    unit: null,
    notes: null,
    source: "manual",
    canonical_status:"custom", canonical_version:1,
    ...over,
  };
}

function bucket(day: string, count: number) {
  return {
    member_id: MEM,
    metric_type: "other",
    custom_metric: "mood",
    day,
    grain: "hour",
    hour: 9,
    count,
    mean: 4,
    min: 4,
    max: 4,
    first: 4,
    last: 4,
    total: 4 * count,
    unit: null,
    mixed_units: false,
  };
}

const COMPLETE = { complete: true, rebuilding: false, truncated: false, version: 1 };
const NOT_BUILT = { complete: false, rebuilding: false, truncated: false, version: 1 };

function json(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
}

/** Stub fetch with one handler per endpoint; every URL the hook asks for is recorded. */
function serve(handlers: {
  daily?: () => unknown;
  raw?: (url: URL) => unknown | Promise<unknown>;
  /** The edge-slice summaries; a Response is returned as is (an error answer). */
  summary?: (url: URL) => unknown;
}) {
  const urls: URL[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = fetchUrl(input);
    urls.push(url);
    if (url.pathname.endsWith("/measurements/daily")) return json(handlers.daily?.() ?? {});
    if (url.pathname.endsWith("/measurements/summary")) {
      const body = handlers.summary?.(url) ?? [];
      return body instanceof Response ? body : json(body);
    }
    if (url.pathname.endsWith("/measurements")) return json(await (handlers.raw?.(url) ?? []));
    return new Promise<Response>(() => {});
  });
  return {
    dailyCalls: () => urls.filter((u) => u.pathname.endsWith("/daily")),
    summaryCalls: () => urls.filter((u) => u.pathname.endsWith("/summary")),
    rawCalls: () => urls.filter((u) => u.pathname.endsWith("/measurements")),
  };
}

function wrapper() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
}

function mood(range: TimeRangeSel) {
  return renderHook(
    () =>
      useMeasurementSeries({
        familyId: FAM,
        memberId: MEM,
        metricType: "other",
        customMetric: "mood",
        seriesKey: "other:mood",
        range,
        window: measurementFetchBounds(range, "UTC"),
        cumulative: false,
      }),
    { wrapper: wrapper() },
  );
}

const localMidnight = (ymd: string) => new Date(`${ymd}T00:00:00`).getTime();
// A day inside any rolling window: a fixed date drifts out of "the last 90 days" as the real date passes.
const recentDay = (daysAgo: number) => new Date(Date.now() - daysAgo * 86_400_000).toISOString().slice(0, 10);

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("listMeasurementIndex", () => {
  const refused = new ApiError(422, "too large", { code: "raw_window_too_large" });
  const storeDown = new ApiError(503, "down", { code: "security_store_unavailable" });
  const rows = [reading("r", 1)];

  it("asks for the index alone", async () => {
    vi.spyOn(api, "getMeasurementIndex").mockResolvedValue({ complete: false, readings: rows });
    const raw = vi.spyOn(api, "listMeasurements");
    expect(await listMeasurementIndex(FAM, MEM)).toEqual({ complete: false, readings: rows });
    expect(raw).not.toHaveBeenCalled();
  });

  it("reads the window itself while the rate-limit store is down", async () => {
    vi.spyOn(api, "getMeasurementIndex").mockRejectedValue(storeDown);
    const raw = vi.spyOn(api, "listMeasurements").mockResolvedValue(rows);
    expect(await listMeasurementIndex(FAM, MEM)).toEqual({ complete: true, readings: rows });
    expect(raw).toHaveBeenCalledExactlyOnceWith(FAM, { member_id: MEM, max_points: 1000 });
  });

  it("names the series from the newest readings when the window is too large to read", async () => {
    const index = vi.spyOn(api, "getMeasurementIndex").mockRejectedValue(refused);
    const raw = vi.spyOn(api, "listMeasurements").mockResolvedValue(rows);
    expect(await listMeasurementIndex(FAM, MEM)).toEqual({ complete: false, newestOnly: true, readings: rows });
    expect(raw).toHaveBeenCalledExactlyOnceWith(FAM, { member_id: MEM, limit: 50 });

    index.mockRejectedValue(storeDown);
    raw.mockReset().mockRejectedValueOnce(refused).mockResolvedValueOnce(rows);
    expect(await listMeasurementIndex(FAM, MEM)).toEqual({ complete: false, newestOnly: true, readings: rows });
  });

  it.each([["a busy server", new ApiError(429, "wait")], ["unreadable data", new ApiError(409, "unreadable")]])(
    "starts no other read after %s", async (_why, error) => {
      vi.spyOn(api, "getMeasurementIndex").mockRejectedValue(error);
      const raw = vi.spyOn(api, "listMeasurements");
      await expect(listMeasurementIndex(FAM, MEM)).rejects.toBe(error);
      expect(raw).not.toHaveBeenCalled();
    });

  it("asks for a refused index again by itself", () => {
    const query = measurementIndexQuery("fam_demo", "mem_self");
    const wait = (error: Error | null, data?: MeasurementIndex) =>
      query.refetchInterval({ state: { error, data } } as Query<MeasurementIndex>);
    expect(wait(new ApiError(429, "refused"))).toBe(60_000);
    expect(wait(new ApiError(429, "refused"), { complete: true, readings: [] })).toBe(60_000);
    expect(wait(new ApiError(409, "unreadable"))).toBe(false);
  });
});

describe("rawSeriesQuery", () => {
  it("keys and filters on the custom series, so siblings under 'other' never share a fetch", () => {
    const win = measurementFetchBounds({preset: "custom", start: "2026-06-01", end: "2026-06-01"}, "UTC");
    const moodQ = rawSeriesQuery(FAM, MEM, "other", "mood", win);
    const waterQ = rawSeriesQuery(FAM, MEM, "other", "water", win);
    expect(moodQ.queryKey).not.toEqual(waterQ.queryKey);
    expect(moodQ.queryKey).toContain("mood");
    // A standard metric keys an empty slot, so its key shape is stable.
    expect(rawSeriesQuery(FAM, MEM, "weight", null, win).queryKey).toContain("");
  });
});

describe("useMeasurementSeries — unreadable history", () => {
  it.each(["raw", "fallback", "promotion", "daily"])(
    "propagates a 409 from %s without plotting an empty or partial series, and retries",
    async (path) => {
      let broken = true;
      const requests: string[] = [];
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = fetchUrl(input);
        const daily = url.pathname.endsWith("/daily");
        requests.push(daily ? "daily" : "raw");
        if (broken && (path === "daily" ? daily : !daily)) {
          return {
            ok: false,
            status: 409,
            headers: new Headers({ "content-type": "application/json" }),
            json: async () => ({ detail: { code: "measurement_data_unreadable" } }),
          } as Response;
        }
        return json(
          daily
            ? {
                coverage: path === "fallback" ? NOT_BUILT : COMPLETE,
                days: [bucket(recentDay(32), 1)],
              }
            : [reading("healthy", 1)],
        );
      });
      const { result } = mood({ preset: path === "raw" ? "7d" : "90d" });
      await waitFor(() => expect(result.current.error).toBeTruthy());
      expect(result.current.error).toMatchObject({ status: 409 });
      expect(isSessionRejected(result.current.error)).toBe(false);
      expect(result.current.points).toEqual([]);
      if (path === "daily") expect(requests).not.toContain("raw");
      broken = false;
      result.current.refetch();
      await waitFor(() => expect(result.current.error).toBeNull());
      await waitFor(() => expect(result.current.points[0]?.id).toBe("healthy"));
    },
  );
});

describe("useMeasurementSeries — sparse → raw promotion", () => {
  it("re-fetches a bucketed window holding ≤ RAW_PROMOTE_MAX_READINGS readings as raw, over the whole window", async () => {
    const net = serve({
      daily: () => ({ coverage: COMPLETE, days: [bucket(recentDay(32), 1)] }),
      raw: () => [reading("r1", 32)],
    });
    const { result } = mood({ preset: "90d" });

    await waitFor(() => expect(result.current.points[0]?.id).toBe("r1"));
    expect(result.current.grain).toBe("raw");
    expect(result.current.promoted).toBe(true);
    expect(result.current.note).toBeNull();
    expect(result.current.isLoading).toBe(false);

    const [raw] = net.rawCalls();
    const win = measurementFetchBounds({ preset: "90d" }, "UTC");
    // The window that was COUNTED is the one fetched: the bucket fetch's start, and no `end` —
    // an end DATE is read as midnight by GET /measurements and would drop today's readings.
    expect(raw.searchParams.get("start")).toBe(win.start);
    expect(raw.searchParams.get("end")).toBe(result.current.rawWindow?.end);
    expect(raw.searchParams.get("custom_metric")).toBe("mood");
    // The promotion cap IS the payload cap, so a promoted window is never decimated.
    expect(raw.searchParams.get("max_points")).toBe(String(RAW_PROMOTE_MAX_READINGS));
    // The page's analytics reuse exactly this window, so the two are one request.
    expect(result.current.rawWindow).toEqual(win);
  });

  it("promotes a window whose buckets sum to exactly the cap", async () => {
    serve({
      daily: () => ({
        coverage: COMPLETE,
        days: [bucket(recentDay(10), 600), bucket(recentDay(9), 400)],
      }),
      raw: () => [reading("r1", 50)],
    });
    const { result } = mood({ preset: "90d" });
    await waitFor(() => expect(result.current.promoted).toBe(true));
  });

  it("does NOT promote a window one reading over the cap — no raw request at all", async () => {
    const net = serve({
      daily: () => ({
        coverage: COMPLETE,
        days: [bucket(recentDay(10), 600), bucket(recentDay(9), 401)],
      }),
    });
    const { result } = mood({ preset: "90d" });

    await waitFor(() => expect(result.current.points).toHaveLength(2));
    expect(result.current.grain).toBe("hour");
    expect(result.current.promoted).toBe(false);
    expect(result.current.points[0].id).toMatch(/^rollup:/);
    expect(net.rawCalls()).toHaveLength(0);
  });

  it("keeps the bucket points on screen while the promoted raw fetch is in flight", async () => {
    let release: (rows: Measurement[]) => void = () => {};
    serve({
      daily: () => ({ coverage: COMPLETE, days: [bucket(recentDay(32), 1)] }),
      raw: () => new Promise<Measurement[]>((r) => (release = r)),
    });
    const { result } = mood({ preset: "90d" });

    await waitFor(() => expect(result.current.promoted).toBe(true));
    // An empty chart here would flash "No readings in this range" over a reading we have.
    expect(result.current.points).toHaveLength(1);
    expect(result.current.points[0].id).toMatch(/^rollup:/);
    expect(result.current.isLoading).toBe(true);

    release([reading("r1", 32)]);
    await waitFor(() => expect(result.current.points[0]?.id).toBe("r1"));
    expect(result.current.isLoading).toBe(false);
  });

  it("promotes 'All' over the bucket fetch's clamped window, and reports an unbounded domain start", async () => {
    const net = serve({
      daily: () => ({ coverage: COMPLETE, days: [bucket(recentDay(32), 1)] }),
      raw: () => [reading("r1", 32)],
    });
    const { result } = mood({ preset: "all" });

    await waitFor(() => expect(result.current.points[0]?.id).toBe("r1"));
    const [raw] = net.rawCalls();
    const counted = clampMeasurementWindow(measurementFetchBounds({ preset: "all" }, "UTC"), 3660);
    // Never 1900-01-01: a decade-old reading the bucket count never saw must not be decrypted.
    expect(raw.searchParams.get("start")).toBe(counted.start);
    expect(raw.searchParams.get("end")).toBe(result.current.rawWindow?.end);
    expect(result.current.domain.startMs).toBeNull();
  });

  it("never promotes a TRUNCATED bucket response — it didn't count the whole window", async () => {
    // A truncated response dropped its oldest buckets, so its count is not the window's: raw-
    // reading the whole window from it would fetch readings nobody counted.
    const net = serve({
      daily: () => ({ coverage: { ...COMPLETE, truncated: true }, days: [bucket(recentDay(32), 1)] }),
      raw: () => [reading("r1", 32)],
    });
    const { result } = mood({ preset: "90d" });

    await waitFor(() => expect(result.current.points).toHaveLength(1));
    expect(result.current.promoted).toBe(false);
    expect(result.current.grain).toBe("hour");
    expect(result.current.points[0].id).toMatch(/^rollup:/);
    expect(result.current.note).toMatch(/^This chart doesn.t reach the very start/);
    expect(net.rawCalls()).toHaveLength(0);
  });

  it("a promoted custom range keeps its own start and end", async () => {
    const net = serve({
      daily: () => ({ coverage: COMPLETE, days: [bucket("2026-03-10", 2)] }),
      raw: () => [reading("r1", 200), reading("r2", 199)],
    });
    const { result } = mood({ preset: "custom", start: "2026-01-01", end: "2026-06-30" });

    await waitFor(() => expect(result.current.promoted).toBe(true));
    const [raw] = net.rawCalls();
    expect(raw.searchParams.get("start")).toBe("2026-01-01T00:00:00.000Z");
    expect(raw.searchParams.get("end")).toBe("2026-07-01T00:00:00.000Z");
    expect(result.current.domain).toEqual({
      startMs: localMidnight("2026-01-01"),
      endMs: Date.parse("2026-07-01T00:00:00Z"),
    });
  });
});

describe("useMeasurementSeries — coverage fallback (unchanged by promotion)", () => {
  it("an unbuilt cache falls back to a BOUNDED raw window and never promotes", async () => {
    const net = serve({
      daily: () => ({ coverage: NOT_BUILT, days: [bucket(recentDay(32), 1)] }),
      raw: () => [reading("r1", 10)],
    });
    const { result } = mood({ preset: "1y" });

    await waitFor(() => expect(result.current.points[0]?.id).toBe("r1"));
    expect(result.current.grain).toBe("raw");
    expect(result.current.promoted).toBe(false);
    expect(result.current.clamped).toBe(true);
    expect(result.current.canShowAnyway).toBe(true);
    expect(result.current.note).toBe(fallbackNote("not-built", RAW_ANALYTICS_DAYS));

    const clamped = clampMeasurementWindow(measurementFetchBounds({ preset: "1y" }, "UTC"), RAW_ANALYTICS_DAYS);
    const [raw] = net.rawCalls();
    expect(raw.searchParams.get("start")).toBe(clamped.start);
    // The chart's sparse domain is the window actually FETCHED — never the selected year, or a
    // sparse fallback series would draw eleven months of axis it holds no data for.
    expect(result.current.domain.startMs).toBe(clamped.startMs);
  });

  it("asks again while the server prepares the history, and says nothing once it is ready", async () => {
    let reads = 0;
    serve({
      daily: () => ({ coverage: ++reads === 1 ? { ...NOT_BUILT, rebuilding: true } : COMPLETE, days: [bucket(recentDay(32), 1)] }),
      raw: () => [reading("r1", 10)],
    });
    const { result } = mood({ preset: "1y" });

    await waitFor(() => expect(result.current.note).toBe(fallbackNote("rebuilding", RAW_ANALYTICS_DAYS)));
    await waitFor(() => expect(result.current.note).toBeNull(), { timeout: 5_000 });
    expect(reads).toBeGreaterThan(1);
  }, 10_000);

  it("'All' reports an unbounded domain start even when a fallback clamped the fetch", async () => {
    // Live apps pass startMs null for All on every path (Android/iOS do): the chart then starts
    // at the first reading instead of drawing a month of empty axis before it.
    const net = serve({
      daily: () => ({ coverage: NOT_BUILT, days: [bucket(recentDay(32), 1)] }),
      raw: () => [reading("r1", 10)],
    });
    const { result } = mood({ preset: "all" });

    await waitFor(() => expect(result.current.points[0]?.id).toBe("r1"));
    const clamped = clampMeasurementWindow(measurementFetchBounds({ preset: "all" }, "UTC"), RAW_ANALYTICS_DAYS);
    const [raw] = net.rawCalls();
    // The fetch itself stays bounded — only the domain's start is left open.
    expect(raw.searchParams.get("start")).toBe(clamped.start);
    expect(result.current.domain.startMs).toBeNull();
  });
});

describe("useMeasurementSeries — fetched-window domain", () => {
  it("a raw window's domain starts at its local fetch floor and is stable across renders", async () => {
    serve({ raw: () => [reading("r1", 3)] });
    const { result, rerender } = mood({ preset: "14d" });

    await waitFor(() => expect(result.current.points).toHaveLength(1));
    const first = result.current.domain;
    expect(first.startMs).toBe(measurementFetchBounds({ preset: "14d" }, "UTC").startMs);
    expect(first.endMs).toBe(measurementFetchBounds({preset: "14d"}, "UTC").endExclusiveMs);
    rerender();
    // Memoised: an object re-created each render would re-run the chart's memos every render.
    expect(result.current.domain).toBe(first);
  });
});


it("measurement_chart_uses_canonical_axis_and_preserves_originals", async () => {
  vi.setSystemTime(new Date("2026-10-18T12:00:00Z"));
  const rows = [3.9, 5, 7, 10, 12].map((v,i) => reading(String(i), 2, {
    metric_type:"blood_glucose", custom_metric:null, value:i===1?90.091:v, unit:i===1?"mg/dL":"mmol/L",
    canonical_value:v, canonical_value2:null, canonical_unit:"mmol/L", canonical_status:"ready", canonical_version:1,
  }));
  const originals = [...rows, {...rows[0],id:"excluded",value:999,canonical_status:"unconvertible"}];
  serve({raw:()=> originals});
  const {result} = renderHook(()=>useMeasurementSeries({familyId:FAM,memberId:MEM,metricType:"blood_glucose",customMetric:null,seriesKey:"blood_glucose",range:{preset:"14d"},window:measurementFetchBounds({preset:"14d"}, "UTC"),cumulative:false}),{wrapper:wrapper()});
  await waitFor(()=>expect(result.current.isLoading).toBe(false));
  expect(result.current.points.map(p=>p.value)).toEqual([3.9,5,7,10,12]);
  expect(result.current.points[1].unit).toBe("mmol/L");
  expect(originals).toHaveLength(6);
  expect(originals[1].value).toBe(90.091);
});

// The account's display unit, applied once to raw points and buckets.
it("charts a canonical weight series in the account's imperial unit, raw and bucketed", async () => {
  vi.setSystemTime(new Date("2026-10-18T12:00:00Z"));
  const kg = (id: string, value: number) => reading(id, 2, {
    metric_type: "weight", custom_metric: null, value: value / 0.45359237, unit: "lb",
    canonical_value: value, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1,
  });
  serve({
    raw: () => [kg("a", 70), kg("b", 80)],
    daily: () => ({ coverage: COMPLETE, days: [{
      ...bucket("2026-09-16", RAW_PROMOTE_MAX_READINGS + 1), metric_type: "weight", custom_metric: null, unit: "kg",
      mean: 75, min: 70, max: 80, first: 70, last: 80, total: 75 * (RAW_PROMOTE_MAX_READINGS + 1),
    }] }),
  });
  const hook = (preset: "14d" | "90d") => renderHook(() => useMeasurementSeries({
    familyId: FAM, memberId: MEM, metricType: "weight", customMetric: null, displayUnit: "lb",
    seriesKey: "weight", range: { preset }, window: measurementFetchBounds({ preset }, "UTC"), cumulative: false,
  }), { wrapper: wrapper() });
  const raw = hook("14d");
  await waitFor(() => expect(raw.result.current.points).toHaveLength(2));
  expect(raw.result.current.points.map(p => [p.value, p.unit])).toEqual([
    [expect.closeTo(70 / 0.45359237, 9), "lb"], [expect.closeTo(80 / 0.45359237, 9), "lb"],
  ]);
  const bucketed = hook("90d");
  await waitFor(() => expect(bucketed.result.current.grain).toBe("hour"));
  const [point] = bucketed.result.current.points;
  expect(point.unit).toBe("lb");
  expect(point.value).toBeCloseTo(75 / 0.45359237, 9);
  expect(point.bucketMax).toBeCloseTo(80 / 0.45359237, 9);
  expect(bucketed.result.current.buckets?.[0].unit).toBe("lb");
});

// A mixed-scale day from an older server is not a "No unit" scale.
it("never offers a mixed-scale bucket as a blank custom scale", async () => {
  const days = [
    { ...bucket("2026-10-16", RAW_PROMOTE_MAX_READINGS + 1), unit: "ml", mean: 500, min: 500, max: 500,
      first: 500, last: 500, total: 500 * (RAW_PROMOTE_MAX_READINGS + 1) },
    { ...bucket("2026-10-15", 2), unit: null, mixed_units: true, mean: null, min: null, max: null,
      first: null, last: null, total: null, unavailable_reason: "mixed_custom_units" },
  ];
  serve({ daily: () => ({ coverage: COMPLETE, days }) });
  const { result } = renderHook(() => useMeasurementSeries({
    familyId: FAM, memberId: MEM, metricType: "other", customMetric: "mood", seriesKey: "other:mood",
    range: { preset: "90d" }, window: measurementFetchBounds({ preset: "90d" }, "UTC"), cumulative: false,
  }), { wrapper: wrapper() });
  await waitFor(() => expect(result.current.units).toEqual(["ml"]));
  expect(result.current.selectedUnit).toBe("ml");
});

it("custom chart inputs select a unit subseries explicitly", async () => {
  const originals=[reading("a",1,{unit:"A",value:2}),reading("b",1,{unit:"B",value:100})];
  serve({raw:()=>originals});
  const {result}=renderHook(()=>useMeasurementSeries({familyId:FAM,memberId:MEM,metricType:"other",customMetric:"mood",customUnit:"B",seriesKey:"other:mood",range:{preset:"14d"},window:measurementFetchBounds({preset:"14d"}, "UTC"),cumulative:false}),{wrapper:wrapper()});
  await waitFor(()=>expect(result.current.isLoading).toBe(false));
  expect(result.current.units).toEqual(["A","B"]);
  expect(result.current.selectedUnit).toBe("B");
  expect(result.current.points.map(p=>p.value)).toEqual([100]);
});

it.each(["A", "B"])("custom bucket analytics use the selected %s scale", async (unit) => {
  const days = ["A", "B"].map((scale) => ({
    ...bucket("2026-10-16", RAW_PROMOTE_MAX_READINGS + 1), unit: scale,
    mean: scale === "A" ? 10 : 1000, min: scale === "A" ? 10 : 1000,
    max: scale === "A" ? 10 : 1000, first: scale === "A" ? 10 : 1000,
    last: scale === "A" ? 10 : 1000,
    total: (scale === "A" ? 10 : 1000) * (RAW_PROMOTE_MAX_READINGS + 1),
  }));
  serve({ daily: () => ({ coverage: COMPLETE, days }) });
  const { result } = renderHook(() => useMeasurementSeries({
    familyId: FAM, memberId: MEM, metricType: "other", customMetric: "mood",
    customUnit: unit, seriesKey: "other:mood", range: { preset: "90d" }, window: measurementFetchBounds({preset: "90d"}, "UTC"), cumulative: false,
  }), { wrapper: wrapper() });
  await waitFor(() => expect(result.current.points).toHaveLength(1));
  const chart = result.current;
  // Analytics come from the summary scoped to this unit subseries (summaryScope), not
  // from these drawing buckets; the chart still draws only the selected scale.
  expect(chart.selectedUnit).toBe(unit);
  expect(chart.points.map(p => p.value)).toEqual([unit === "A" ? 10 : 1000]);
  expect(chart.buckets?.map(b => b.unit)).toEqual([unit]);
  expect(chart.retainedCount).toBe(RAW_PROMOTE_MAX_READINGS + 1);
});

it("a 422 raw read preserves the session and shows the read failure", async () => {
  vi.spyOn(globalThis,"fetch").mockResolvedValue({ok:false,status:422,json:async()=>({detail:{code:"measurement_window_invalid"}})} as Response);
  const {result}=mood({preset:"14d"});
  await waitFor(()=>expect(result.current.error).toMatchObject({status:422}));
  expect(isSessionRejected(result.current.error)).toBe(false);
  expect(result.current.points).toEqual([]);
});

it("a stale person's result cannot replace the current canonical series", async () => {
  let resolveOld!: (rows: Measurement[])=>void;
  let oldRequested=false;
  const old=new Promise<Measurement[]>(resolve=>{resolveOld=resolve;});
  const newest=[reading("current",1,{member_id:"current",measured_at:"2026-10-16T09:00:00Z"})];
  serve({raw:url=>{if(url.searchParams.get("member_id")==="old"){oldRequested=true;return old;}return newest;}});
  const {result,rerender}=renderHook(({memberId})=>useMeasurementSeries({familyId:FAM,memberId,metricType:"other",customMetric:"mood",seriesKey:"other:mood",range:{preset:"custom",start:"2026-10-15",end:"2026-10-18"},window:measurementFetchBounds({preset:"custom",start:"2026-10-15",end:"2026-10-18"}, "UTC"),cumulative:false}),{initialProps:{memberId:"old"},wrapper:wrapper()});
  await waitFor(()=>expect(oldRequested).toBe(true));
  rerender({memberId:"current"});
  await waitFor(()=>expect(result.current.points[0]?.id).toBe("current"));
  resolveOld([reading("stale",1,{member_id:"old",measured_at:"2026-10-16T08:00:00Z"})]);
  await old;
  await waitFor(()=>expect(result.current.points.map(p=>p.id)).toEqual(["current"]));
});

const PLANS = bucketPlans as {
  name: string; tz: string; sel: TimeRangeSel; now: string; grain: "day" | "hour";
  plan: { start: string; end: string; edges: { day: string; hour: number; start: string; end: string }[] };
}[];

/** A heart-rate edge-slice summary, as `/measurements/summary` answers for one slice. */
function sliceSummary(n: number, mean: number) {
  return {
    member_id: MEM, metric_type: "heart_rate", custom_metric: null, unit: "bpm", mixed_units: false,
    n, n_total: n, excluded_unconvertible: 0, mean, min: mean - 5, max: mean + 5, first: mean, last: mean,
    start: null, end: null,
  };
}

function hrBucket(day: string, count: number, mean: number) {
  return {
    member_id: MEM, metric_type: "heart_rate", custom_metric: null, day, grain: "day", hour: -1,
    count, n_total: count, mean, min: mean - 10, max: mean + 10, first: mean, last: mean,
    total: mean * count, unit: "bpm", mixed_units: false,
  };
}

function heartRate(range: TimeRangeSel, win: ReturnType<typeof measurementFetchBounds>) {
  return renderHook(() => useMeasurementSeries({
    familyId: FAM, memberId: MEM, metricType: "heart_rate", customMetric: null,
    seriesKey: "heart_rate", range, window: win, cumulative: false,
  }), { wrapper: wrapper() });
}

const errorAnswer = (status: number, detail: unknown) =>
  new Response(JSON.stringify({ detail }), { status, headers: { "content-type": "application/json" } });

describe("account-zone request/domain membership", () => {
  it.each(measurementWindows.filter(v => ["Europe/London", "Asia/Kathmandu"].includes(v.tz)))(
    "keeps canonical raw inputs and exclusions within $tz on $date",
    async ({date, tz, end}) => {
      const range = {preset: "custom", start: date, end: date};
      const win = measurementFetchBounds(range, tz);
      const original = reading("entered-mg", 0, {
        metric_type: "blood_glucose", custom_metric: null, measured_at: win.start,
        value: 90.091, unit: "mg/dL", canonical_value: 5, canonical_value2: null,
        canonical_unit: "mmol/L", canonical_status: "ready", canonical_version: 1,
      });
      const last = {...original, id: "last", value: 7, unit: "mmol/L", canonical_value: 7,
        measured_at: new Date(Date.parse(end) - 1).toISOString().replace(".999Z", ".999999Z")};
      const excluded = {...original, id: "review", value: 999, unit: "cups",
        canonical_value: null, canonical_unit: null, canonical_status: "unconvertible" as const,
        measured_at: new Date(win.startMs + 60_000).toISOString()};
      const rows = [original, last, excluded,
        {...excluded, id: "before", measured_at: new Date(win.startMs - 1).toISOString()},
        {...original, id: "next", measured_at: win.end, value: 999, canonical_value: 999}];
      const net = serve({raw: () => rows});
      const {result} = renderHook(() => useMeasurementSeries({
        familyId: FAM, memberId: MEM, metricType: "blood_glucose", customMetric: null,
        seriesKey: "blood_glucose", range, window: win, cumulative: false,
      }), {wrapper: wrapper()});
      await waitFor(() => expect(result.current.isLoading).toBe(false));
      expect(net.dailyCalls()).toHaveLength(0);
      expect(result.current.points.map(p => [p.id, p.value, p.unit])).toEqual([
        ["entered-mg", 5, "mmol/L"], ["last", 7, "mmol/L"],
      ]);
      expect(result.current.retainedCount).toBe(3);
      expect(result.current.note).toBe("1 excluded from calculations — Unit needs review.");
      expect(result.current.domain).toEqual({startMs: win.startMs, endMs: Date.parse(end)});
      expect(original.value).toBe(90.091);
      expect(original.unit).toBe("mg/dL");
      const request = net.rawCalls()[0].searchParams;
      expect([request.get("start"), request.get("end"), request.get("tz")]).toEqual([win.start, win.end, tz]);
    },
  );

  // Every zone reads its whole window at bucket
  // resolution — interior UTC buckets plus exact edge slices — instead of a 30-day raw fallback.
  it.each(PLANS)("$name: asks for the plan's UTC dates and reads each edge slice exactly", async (v) => {
    const win = measurementFetchBounds(v.sel, v.tz, Date.parse(v.now));
    const net = serve({daily: () => ({coverage: COMPLETE, days: []}), summary: () => []});
    const {result} = heartRate(v.sel, win);
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(net.dailyCalls().map(u => [u.searchParams.get("start"), u.searchParams.get("end"), u.searchParams.get("grain")]))
      .toEqual([[v.plan.start, v.plan.end, v.grain]]);
    expect(net.summaryCalls().map(u => [Date.parse(u.searchParams.get("start")!), Date.parse(u.searchParams.get("end")!), u.searchParams.get("tz")]))
      .toEqual(v.plan.edges.map(e => [Date.parse(e.start), Date.parse(e.end), v.tz]));
    expect(net.summaryCalls().every(u => u.searchParams.get("metric_type") === "heart_rate")).toBe(true);
    expect(net.rawCalls()).toHaveLength(0);
    expect(result.current.grain).toBe(v.grain);
    expect(result.current.note).toBeNull();
  });

  it("plots whole interior buckets and exact edge slices, never a partial cached bucket", async () => {
    const range = {preset: "1y"};
    const win = measurementFetchBounds(range, "Asia/Kathmandu", Date.parse("2026-10-16T12:00:00Z"));
    const net = serve({
      daily: () => ({coverage: COMPLETE, days: [
        // The partial first and last UTC days: their cached aggregates hold readings outside the window.
        hrBucket("2025-10-16", 5000, 200), hrBucket("2026-01-10", 2000, 70), hrBucket("2026-10-16", 5000, 200),
      ]}),
      summary: (url) => Date.parse(url.searchParams.get("start")!) === win.startMs ? [sliceSummary(10, 60)] : [sliceSummary(20, 80)],
    });
    const {result} = heartRate(range, win);
    await waitFor(() => expect(result.current.points).toHaveLength(3));
    expect(result.current.grain).toBe("day");
    expect(result.current.points.map(p => [p.measured_at, p.value, p.bucketCount])).toEqual([
      // Midday of the first UTC day precedes the window's 18:15Z start, so the stamp moves into it.
      ["2025-10-16T18:15:00.000Z", 60, 10],
      ["2026-01-10T12:00:00.000Z", 70, 2000],
      ["2026-10-16T12:00:00.000Z", 80, 20],
    ]);
    expect(result.current.points.every(p => measurementContains(Date.parse(p.measured_at), win))).toBe(true);
    expect(result.current.retainedCount).toBe(2030);
    expect(net.rawCalls()).toHaveLength(0);
    expect(result.current.note).toBeNull();
    expect(result.current.canShowAnyway).toBe(false);
  });

  it("stamps a New York last edge inside its 00:00–04:00Z slice", async () => {
    const range = {preset: "1y"};
    const win = measurementFetchBounds(range, "America/New_York", Date.parse("2026-10-16T12:00:00Z"));
    serve({
      daily: () => ({coverage: COMPLETE, days: [hrBucket("2026-01-10", 2000, 70)]}),
      summary: (url) => Date.parse(url.searchParams.get("end")!) === win.endExclusiveMs ? [sliceSummary(20, 80)] : [],
    });
    const {result} = heartRate(range, win);
    await waitFor(() => expect(result.current.points).toHaveLength(2));
    expect(result.current.points.map(p => p.measured_at)).toEqual(["2026-01-10T12:00:00.000Z", "2026-10-17T03:59:59.999Z"]);
  });

  it("an edge slice that fails falls back to the bounded raw window, with Show anyway", async () => {
    const range = {preset: "1y"};
    const win = measurementFetchBounds(range, "America/New_York", Date.parse("2026-10-16T12:00:00Z"));
    const net = serve({
      daily: () => ({coverage: COMPLETE, days: [hrBucket("2026-01-10", 2000, 70)]}),
      summary: () => errorAnswer(500, "boom"),
      raw: () => [reading("r1", 0, {metric_type: "heart_rate", custom_metric: null, unit: "bpm", value: 70,
        canonical_value: 70, canonical_value2: null, canonical_unit: "bpm", canonical_status: "ready",
        measured_at: "2026-10-16T12:00:00Z"})],
    });
    const {result} = heartRate(range, win);
    await waitFor(() => expect(result.current.points.map(p => p.id)).toEqual(["r1"]));
    expect(result.current).toMatchObject({grain: "raw", fallback: "error", clamped: true, canShowAnyway: true});
    expect(result.current.note).toBe(fallbackNote("error", RAW_ANALYTICS_DAYS));
    const raw = net.rawCalls()[0].searchParams;
    expect(raw.get("start")).toBe(clampMeasurementWindow(win, RAW_ANALYTICS_DAYS).start);
    expect(raw.get("max_points")).toBe(String(RAW_PROMOTE_MAX_READINGS));
  });

  it("an unreadable edge slice is a read failure, never a bucketed or raw substitute", async () => {
    const range = {preset: "1y"};
    const win = measurementFetchBounds(range, "Asia/Kathmandu", Date.parse("2026-10-16T12:00:00Z"));
    const net = serve({
      daily: () => ({coverage: COMPLETE, days: [hrBucket("2026-01-10", 2000, 70)]}),
      summary: () => errorAnswer(409, {code: "measurement_data_unreadable"}),
    });
    const {result} = heartRate(range, win);
    await waitFor(() => expect(result.current.error).toMatchObject({status: 409}));
    expect(isSessionRejected(result.current.error)).toBe(false);
    expect(result.current.points).toEqual([]);
    expect(net.rawCalls()).toHaveLength(0);
  });

  it.each([[301, false], [300, true]])("counts the edge slices before promoting (last edge %i → promoted %s)", async (lastEdge, promoted) => {
    const range = {preset: "1y"};
    const win = measurementFetchBounds(range, "Asia/Kathmandu", Date.parse("2026-10-16T12:00:00Z"));
    const net = serve({
      daily: () => ({coverage: COMPLETE, days: [hrBucket("2026-01-10", 400, 70)]}),
      summary: (url) => [sliceSummary(Date.parse(url.searchParams.get("start")!) === win.startMs ? 300 : lastEdge, 70)],
      raw: () => [],
    });
    const {result} = heartRate(range, win);
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.promoted).toBe(promoted);
    if (!promoted) {
      expect(net.rawCalls()).toHaveLength(0);
      return;
    }
    // The promoted read is the counted window exactly: account midnights, never UTC dates.
    const raw = net.rawCalls()[0].searchParams;
    expect([raw.get("start"), raw.get("end"), raw.get("tz")]).toEqual([win.start, win.end, "Asia/Kathmandu"]);
  });

  it("fetches and plots exactly the Kathmandu selection", async () => {
    const range = {preset: "custom", start: "2026-10-16", end: "2026-10-16"};
    const win = measurementFetchBounds(range, "Asia/Kathmandu");
    const server = serve({raw: () => [reading("last", 0, {measured_at: "2026-10-16T18:14:59.999999Z"}), reading("next", 0, {measured_at: win.end, value: 999})]});
    const {result} = renderHook(() => useMeasurementSeries({familyId: FAM, memberId: MEM, metricType: "other", customMetric: "mood", seriesKey: "other:mood", range, window: win, cumulative: false}), {wrapper: wrapper()});
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.points.map(x => x.id)).toEqual(["last"]);
    expect(result.current.domain).toEqual({startMs: win.startMs, endMs: win.endExclusiveMs});
    const q = server.rawCalls()[0].searchParams;
    expect([q.get("start"), q.get("end"), q.get("tz")]).toEqual([win.start, win.end, win.tz]);
  });

  it("a Kathmandu coverage fallback stays bounded, and Show anyway widens only to 366 account days", async () => {
    const range = {preset: "custom", start: "2020-01-01", end: "2026-10-16"};
    const win = measurementFetchBounds(range, "Asia/Kathmandu");
    const net = serve({daily: () => ({coverage: NOT_BUILT, days: []}), summary: () => [], raw: () => [reading("last", 0, {measured_at: "2026-10-16T18:14:59.999999Z"}), reading("outside", 0, {measured_at: win.end, value: 999})]});
    const {result, rerender} = renderHook(({escape}) => useMeasurementSeries({familyId: FAM, memberId: MEM, metricType: "other", customMetric: "mood", seriesKey: "other:mood", range, window: win, cumulative: false, showRawAnyway: escape}), {wrapper: wrapper(), initialProps: {escape: false}});
    await waitFor(() => expect(result.current.points.map(p => p.id)).toEqual(["last"]));
    expect(result.current).toMatchObject({grain: "raw", fallback: "not-built", clamped: true, canShowAnyway: true});
    expect(result.current.note).toBe(fallbackNote("not-built", RAW_ANALYTICS_DAYS));
    expect(result.current.rawWindow).toEqual(clampMeasurementWindow(win, 30));
    expect(result.current.domain).toEqual({startMs: Date.parse("2026-09-16T18:15:00Z"), endMs: win.endExclusiveMs});
    rerender({escape: true});
    await waitFor(() => expect(net.rawCalls()).toHaveLength(2));
    expect(result.current.rawWindow).toEqual(clampMeasurementWindow(win, 366));
    expect(result.current.rawWindow?.end).toBe(win.end);
    expect(result.current.note).toBe("Showing every reading from the last 366 days.");
  });

  it("keys exact raw reads by their captured zone", () => {
    const range = {preset: "custom", start: "2026-10-16", end: "2026-10-16"};
    const a = measurementFetchBounds(range, "UTC");
    const b = measurementFetchBounds(range, "Asia/Kathmandu");
    expect(rawSeriesQuery(FAM, MEM, "weight", null, a).queryKey).not.toEqual(rawSeriesQuery(FAM, MEM, "weight", null, b).queryKey);
    expect(rawSeriesQuery(FAM, MEM, "weight", null, {...a, tz: "Europe/London"}).queryKey).not.toEqual(rawSeriesQuery(FAM, MEM, "weight", null, a).queryKey);
  });

  // Re-anchored on the owner's ruling: a one-day selection reads raw
  // canonical samples, so no whole edge-day bucket (holding the outside 25s) can be drawn.
  it("canonical_edge_window_uses_raw_and_exclusion_counts", async () => {
    const range = {preset: "custom", start: "2026-10-25", end: "2026-10-25"};
    const win = measurementFetchBounds(range, "Europe/London");
    expect([win.startMs, win.endExclusiveMs]).toEqual([Date.parse("2026-10-24T23:00:00Z"), Date.parse("2026-10-26T00:00:00Z")]);
    const glucose = (id: string, at: string, over: Partial<Measurement> = {}) => reading(id, 0, {
      metric_type: "blood_glucose", custom_metric: null, measured_at: at, value: 90.091, unit: "mg/dL",
      canonical_value: 5, canonical_value2: null, canonical_unit: "mmol/L", canonical_status: "ready",
      canonical_version: 1, ...over,
    });
    const outside = {value: 450.455, canonical_value: 25};
    const rows = [
      glucose("before", "2026-10-24T22:59:59.999Z", outside),
      glucose("start", win.start),
      glucose("first-0130", "2026-10-25T01:30:00+01:00", {value: 5, unit: "mmol/L"}),
      glucose("second-0130", "2026-10-25T01:30:00+00:00", {value: 5, unit: "mmol/L"}),
      glucose("review", "2026-10-25T12:00:00Z", {value: 99999, canonical_value: null,
        canonical_unit: null, canonical_status: "unconvertible"}),
      glucose("last-ms", "2026-10-25T23:59:59.999Z"),
      glucose("end", win.end, outside),
    ];
    const net = serve({daily: () => ({coverage: COMPLETE, days: []}), raw: () => rows});
    const {result} = renderHook(() => useMeasurementSeries({
      familyId: FAM, memberId: MEM, metricType: "blood_glucose", customMetric: null,
      seriesKey: "blood_glucose", range, window: win, cumulative: false,
    }), {wrapper: wrapper()});
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(net.dailyCalls()).toHaveLength(0);
    expect(result.current.points.map(p => [p.id, p.value, p.unit])).toEqual([
      ["start", 5, "mmol/L"], ["first-0130", 5, "mmol/L"], ["second-0130", 5, "mmol/L"],
      ["last-ms", 5, "mmol/L"],
    ]);
    expect(result.current.points.every(p => p.bucketCount == null)).toBe(true);
    expect(result.current.note).toBe("1 excluded from calculations — Unit needs review.");
    const request = net.rawCalls()[0].searchParams;
    // The window's exclusive end is sent once, unchanged — never incremented again.
    expect([request.get("start"), request.get("end"), request.get("tz")]).toEqual([win.start, win.end, "Europe/London"]);
  });

  it("keeps fourteen autumn account days at raw grain despite the extra hour", async () => {
    const range = {preset: "14d"};
    const win = measurementFetchBounds(range, "Europe/London", Date.parse("2026-10-25T12:00:00Z"));
    const net = serve({raw: () => []});
    const {result} = renderHook(() => useMeasurementSeries({familyId: FAM, memberId: MEM, metricType: "other", customMetric: "mood", seriesKey: "other:mood", range, window: win, cumulative: false}), {wrapper: wrapper()});
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(net.dailyCalls()).toHaveLength(0);
    expect(net.summaryCalls()).toHaveLength(0);
    expect(net.rawCalls()).toHaveLength(1);
  });
});

// GET /measurements answers 422 raw_window_too_large above 100,000 candidate
// readings (a fortnight of 5-second heart rate is ~240k). The chart must open on the hour buckets,
// once, with an honest note — never the refusal sentence over an empty chart, never a raw retry
// loop. TWIN: Android MeasurementsRead (`RawRefusalReadTest`) ↔ iOS MeasurementsScreen.
describe("useMeasurementSeries — raw window refused", () => {
  const refusal = () => errorAnswer(422, {
    code: "raw_window_too_large",
    message: "Choose a shorter date range or use hourly or daily views to show this data.",
    max_readings: 100000,
  });
  const hourBucket = (day: string, hour: number, count: number, mean: number) => ({
    ...hrBucket(day, count, mean), grain: "hour", hour,
  });
  function serveRefused(coverage: typeof COMPLETE) {
    const urls: URL[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = fetchUrl(input);
      urls.push(url);
      if (url.pathname.endsWith("/measurements/daily")) {
        return json({ coverage, days: [hourBucket(recentDay(2), 10, 720, 72), hourBucket(recentDay(1), 9, 720, 70)] });
      }
      if (url.pathname.endsWith("/measurements/summary")) return json([]);
      if (url.pathname.endsWith("/measurements")) return refusal();
      return new Promise<Response>(() => {});
    });
    return {
      daily: () => urls.filter((u) => u.pathname.endsWith("/measurements/daily")),
      raw: () => urls.filter((u) => u.pathname.endsWith("/measurements")),
    };
  }

  it("charts the hour buckets on first open, with the refusal note and no Show anyway", async () => {
    const range = { preset: "7d" };
    const win = measurementFetchBounds(range, "UTC");
    const net = serveRefused(COMPLETE);
    const { result } = heartRate(range, win);
    await waitFor(() => expect(result.current.points).toHaveLength(2));
    expect(result.current).toMatchObject({
      grain: "hour", fallback: "raw-too-large", canShowAnyway: false, promoted: false, clamped: false, error: null,
    });
    expect(result.current.note).toBe(rawRefusedNote("hour"));
    expect(result.current.buckets).toHaveLength(2);
    expect(result.current.points[0]).toMatchObject({ value: 72, bucketMin: 62, bucketMax: 82 });
    expect(net.daily().map((u) => u.searchParams.get("grain"))).toEqual(["hour"]);
    // One raw request — the refused one — and never another.
    expect(net.raw()).toHaveLength(1);
    result.current.refetch();
    await waitFor(() => expect(net.daily().length).toBeGreaterThan(1));
    expect(net.raw()).toHaveLength(1);
  });

  it("buckets that cannot stand in leave the refusal as the answer, without a raw loop", async () => {
    const range = { preset: "7d" };
    const win = measurementFetchBounds(range, "UTC");
    const net = serveRefused(NOT_BUILT);
    const { result } = heartRate(range, win);
    await waitFor(() => expect(result.current.error).toMatchObject({ status: 422 }));
    expect(isSessionRejected(result.current.error)).toBe(false);
    expect(result.current.points).toEqual([]);
    expect(result.current.canShowAnyway).toBe(false);
    expect(net.raw()).toHaveLength(1);
  });
});
