// Regression: the at-a-glance sparkline tile's status chip must honour a person's saved
// reference-range OVERRIDE, not just the built-in default — otherwise editing a reference range
// updates the chart band + analytics but leaves the sparkline chip frozen on the default
// (the reported "insights don't update" bug). blood_glucose default is 3.9–7.8 mmol/L, so a
// reading of 7.0 is "Normal" by default but "High" under a 4–6.5 override — the chip must say High.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MeasurementSparklines } from "./MeasurementSparklines";
import { ApiError, NetworkError, api } from "@/lib/api";
import { tileBucketsKey, tileFetchWindow, tileLatestKey, tileRawKey } from "@/lib/tileSeries";
import type { Me, Measurement, MeasurementDaily, MeasurementDailyResponse, MetricRange, SeriesSummary } from "@/lib/types";
import type { ResolvedRange } from "@/lib/measurementSummary";
import { resolvedBand, seedReadingPolicy, summaryCase } from "@/test/measurementSummaryFixtures";
import { AuthContext } from "@/providers/AuthProvider";
import { demoMe } from "../../.storybook/withApp";
import { formatDate } from "@/lib/utils";

// This component uses api QUERIES (left real by the harness mock); we seed the cache + freeze it
// so no network is attempted.
vi.unmock("@/lib/api");
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));

const FAM = "fam1";
const MEM = "mem1";

const readings: Measurement[] = [
  {
    id: "m1",
    member_id: MEM,
    metric_type: "blood_glucose",
    unit: "mmol/L",
    measured_at: "2026-07-01T08:00:00Z",
    value: 6.0, canonical_value:6,canonical_value2:null,canonical_unit:"mmol/L",canonical_status:"ready",canonical_version:1,
    source: "manual",
  } as Measurement,
  {
    id: "m2",
    member_id: MEM,
    metric_type: "blood_glucose",
    unit: "mmol/L",
    measured_at: "2026-07-02T08:00:00Z",
    value: 7.0, canonical_value:7,canonical_value2:null,canonical_unit:"mmol/L",canonical_status:"ready",canonical_version:1, // Normal under the 3.9–7.8 default; High under the 4–6.5 override.
    source: "manual",
  } as Measurement,
];

const overrides: MetricRange[] = [
  {
    id: "r1",
    member_id: MEM,
    metric_type: "blood_glucose",
    custom_metric: null,
    unit: "mmol/L",
    low: 4,
    high: 6.5,
    target: null,
    favorite: false,
  } as MetricRange,
];

/** The signed-in account the tiles read their display units from (null = no /me yet). */
const auth = (user: Me | null) => ({
  user, loading: false, sessionUnverified: false, login: async () => null,
  completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {},
});

/** `policies`: the delivered server policy for each tile's latest original. */
function renderWith(ranges: MetricRange[], rows: Measurement[] = readings, user: Me | null = null,
  policies: [Measurement, ResolvedRange][] = []) {
  const qc = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity, retry: false } },
  });
  qc.setQueryData(["measurements", FAM, MEM], { complete: true, readings: rows });
  qc.setQueryData(["metric-ranges", FAM, MEM], ranges);
  for (const [row, range] of policies) seedReadingPolicy(qc, FAM, [row], range);
  const tree = (account: Me | null) => (
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider value={auth(account)}>
          <MeasurementSparklines familyId={FAM} memberId={MEM} />
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(tree(user));
  return { ...view, rerenderAs: (account: Me | null) => view.rerender(tree(account)) };
}

const tileRows = [
  { ...readings[1], id: "g", value: 126.1274, unit: "mg/dL", canonical_value: 7, measured_at: "2026-10-16T08:00:00Z" },
  { ...readings[1], id: "w", metric_type: "weight", value: 70, unit: "kg", canonical_value: 70, canonical_unit: "kg", measured_at: "2026-10-16T09:00:00Z" },
] as Measurement[];
const usAccount: Me = { ...demoMe, country: "US", unit_system: "imperial", temperature_unit: "f" };

// A US/imperial account reads its tiles in lb and mg/dL, never the
// canonical kg and mmol/L, while the original entered row is untouched.
it("shows each tile in the account's display unit", () => {
  renderWith([], tileRows, usAccount);
  expect(screen.getByText("154.3")).toBeTruthy();
  expect(screen.getByText("lb")).toBeTruthy();
  expect(screen.getByText("126.1")).toBeTruthy();
  expect(screen.getByText("mg/dL")).toBeTruthy();
  expect(screen.queryByText("kg")).toBeNull();
  expect(tileRows[1].value).toBe(70);
});

// The tiles read the account from AuthContext, so a Settings change to the
// unit system (a new /me) re-renders them in the new unit.
it("re-renders its tiles when the account's unit system changes", () => {
  const { rerenderAs } = renderWith([], tileRows, { ...usAccount, unit_system: "metric" });
  expect(screen.getByText("70")).toBeTruthy();
  expect(screen.getByText("kg")).toBeTruthy();
  rerenderAs(usAccount);
  expect(screen.getByText("154.3")).toBeTruthy();
  expect(screen.getByText("lb")).toBeTruthy();
  expect(screen.queryByText("kg")).toBeNull();
});

// The band beside the verdict prints like a reading, so a US tile reads
// "70.3–140.5" (the 3.9–7.8 mmol/L default in mg/dL), never 70.27098–140.54196.
it("rounds the converted band on a US account's tile", () => {
  renderWith([], tileRows, usAccount, [[tileRows[0], resolvedBand("mmol/L", { low: 3.9, high: 7.8 })]]);
  expect(screen.getByText("70.3–140.5")).toBeTruthy();
  expect(screen.queryByText(/70\.27/)).toBeNull();
});

it("rounds a blood-pressure tile's band pair like a reading", () => {
  const bp = { ...readings[0], id: "bp", metric_type: "blood_pressure", unit: "mmHg", value: 118, value2: 76,
    canonical_value: 118, canonical_value2: 76, canonical_unit: "mmHg" } as Measurement;
  renderWith([], [bp], null,
    [[bp, resolvedBand("mmHg", { low: 90.25, high: 120, value2_low: 60, value2_high: 80.5 }, "Personal target")]]);
  expect(screen.getByText("90.3–120/60–80.5")).toBeTruthy();
});

it("keeps separate custom scale labels and navigation for different days", () => {
  renderWith([], [
    { ...readings[0], id: "ml", metric_type: "other", custom_metric: "hydration", unit: "ml", value: 500, canonical_status: "custom", measured_at: "2026-10-15T08:00:00Z" },
    { ...readings[0], id: "l", metric_type: "other", custom_metric: "hydration", unit: "l", value: 0.5, canonical_status: "custom", measured_at: "2026-10-16T08:00:00Z" },
  ]);
  for (const unit of ["ml", "l"]) {
    const link = screen.getByRole("link", { name: new RegExp(`Hydration \\(${unit}\\)`) });
    expect(link.getAttribute("href")).toBe(`/measurements?member=${MEM}&metric=other%3Ahydration&unit=${unit}`);
  }
});

it("withholds latest when an excluded original follows an eligible morning reading", () => {
  renderWith([], [
    { ...readings[0], measured_at: "2026-10-16T08:00:00Z" },
    { ...readings[0], id: "excluded", measured_at: "2026-10-16T09:00:00Z", value: 999, unit: "cups", canonical_status: "unconvertible", canonical_value: null, canonical_unit: null },
  ]);
  expect(screen.getByText("Latest unavailable · 1 excluded from calculations")).toBeTruthy();
  expect(screen.queryByText("Within your range")).toBeNull();
});

describe("MeasurementSparklines reference-band chip", () => {
  it("classifies against the delivered personal target, not a local default", () => {
    renderWith(overrides, readings, null, [[readings[1], resolvedBand("mmol/L", { low: 4, high: 6.5 }, "Personal target")]]);
    // Personal band shown + latest 7.0 flagged High (would be Normal on the 3.9–7.8 general band).
    // getByText throws if absent, so a returned node IS the presence assertion.
    expect(screen.getByText("Above your range")).toBeTruthy();
    expect(screen.getByText(/^4.6\.5$/)).toBeTruthy(); // "4–6.5", dash-agnostic
    expect(screen.queryByText("Within your range")).toBeNull();
  });

  it("classifies against whatever band the server delivers, whatever its label", () => {
    renderWith([], readings, null, [[readings[1], resolvedBand("mmol/L", { low: 3.9, high: 7.8 })]]);
    // 7.0 is within the delivered 3.9–7.8 band.
    expect(screen.getByText("Within your range")).toBeTruthy();
    expect(screen.getByText(/^3\.9.7\.8$/)).toBeTruthy();
  });

  it("shows no status without a delivered policy, never a local default band", () => {
    renderWith(overrides);
    expect(screen.queryByText("Within your range")).toBeNull();
    expect(screen.queryByText("Above your range")).toBeNull();
    expect(screen.queryByText(/^4.6\.5$/)).toBeNull();
    // Nor a sampled Rising/Falling pill in its place.
    expect(screen.queryByText(/Rising|Falling|Steady/)).toBeNull();
  });

  // A blood-pressure verdict driven by systolic alone called 118/95 "Normal" while the
  // analytics panel on the same screen said "Stage 2 hypertension". The tile must react to the
  // diastolic band too.
  it("flags a blood-pressure reading whose diastolic is high", () => {
    const bp = [
      {
        id: "bp1",
        member_id: MEM,
        metric_type: "blood_pressure",
        unit: "mmHg",
        measured_at: "2026-07-02T08:00:00Z",
        value: 118,
        value2: 95, canonical_value:118,canonical_value2:95,canonical_unit:"mmHg",canonical_status:"ready",canonical_version:1,
        source: "manual",
      } as Measurement,
    ];
    renderWith([], bp, null, [[bp[0], resolvedBand("mmHg", { low: 90, high: 120, value2_low: 60, value2_high: 80 })]]);
    expect(screen.getByText("Above your range")).toBeTruthy();
    expect(screen.queryByText("Within your range")).toBeNull();
    // Both bands beside the verdict: "High · 90–120" read as a bug next to 118, which IS inside
    // 90–120 — the diastolic band is what the 95 broke. TWIN: Android/iOS `sparkStatus`.
    expect(screen.getByText("90–120/60–80")).toBeTruthy();
  });

  it("names the person's own diastolic band on a blood-pressure tile", () => {
    const bp = [
      {
        id: "bp1",
        member_id: MEM,
        metric_type: "blood_pressure",
        unit: "mmHg",
        measured_at: "2026-07-02T08:00:00Z",
        value: 118,
        value2: 76, canonical_value:118,canonical_value2:76,canonical_unit:"mmHg",canonical_status:"ready",canonical_version:1,
        source: "manual",
      } as Measurement,
    ];
    const own = [
      {
        id: "r2",
        member_id: MEM,
        metric_type: "blood_pressure",
        custom_metric: null,
        unit: "mmHg",
        low: 92.5,
        high: 125,
        target: null,
        value2_low: 65,
        value2_high: 85,
        favorite: false,
      } as MetricRange,
    ];
    renderWith(own, bp, null, [[bp[0], resolvedBand("mmHg", { low: 92.5, high: 125, value2_low: 65, value2_high: 85 }, "Personal target")]]);
    expect(screen.getByText("Within your range")).toBeTruthy();
    expect(screen.getByText("92.5–125/65–85")).toBeTruthy();
  });
});

// A tile with fewer than 2 values used to draw an empty sparkline box over an empty trend row
// It now says what there is instead.
describe("MeasurementSparklines sparse tile", () => {
  // "This year" is part of the rule, so pin the clock: the readings below are all 2026.
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-09-26T12:00:00Z"));
  });
  afterEach(() => {
    vi.useRealTimers();
    localStorage.clear();
  });

  // The Sparkline primitive's own svg (the tile's star icon is an svg too).
  const sparkline = (c: HTMLElement) => c.querySelector("svg.h-8");
  const short = (iso: string) => formatDate(iso, { month: "short", day: "numeric" });

  // TWIN: Android/iOS `fmtShortDay` add the year the same way.
  it("adds the year when the only reading is from an earlier year", () => {
    const mood = {
      id: "x0",
      member_id: MEM,
      metric_type: "other",
      custom_metric: "mood",
      unit: null,
      measured_at: "2025-08-25T09:00:00Z",
      value: 4, canonical_status:"custom",canonical_version:1,
      source: "manual",
    } as Measurement;
    renderWith([], [mood]);
    expect(
      screen.getByText(
        `1 reading · ${formatDate(mood.measured_at, { month: "short", day: "numeric", year: "numeric" })}`,
      ),
    ).toBeTruthy();
  });

  it("names the single reading and its date in place of the sparkline", () => {
    const mood = {
      id: "x1",
      member_id: MEM,
      metric_type: "other",
      custom_metric: "mood",
      unit: null,
      measured_at: "2026-08-25T09:00:00Z",
      value: 4, canonical_status:"custom",canonical_version:1,
      source: "manual",
    } as Measurement;
    const { container } = renderWith([], [mood]);
    expect(screen.getByText(`1 reading · ${short(mood.measured_at)}`)).toBeTruthy();
    expect(sparkline(container)).toBeNull();
  });

  it("says 'Latest' when the sparkline window left too few values of a longer series", () => {
    // Both readings are months old; a 7-day sparkline window keeps neither.
    localStorage.setItem("mm_sparkline_days", "7");
    const { container } = renderWith([]);
    expect(screen.getByText(`Latest · ${short(readings[1].measured_at)}`)).toBeTruthy();
    expect(sparkline(container)).toBeNull();
  });

  it("draws the sparkline as before from two values", () => {
    const { container } = renderWith([]);
    expect(sparkline(container)).not.toBeNull();
    expect(screen.queryByText(/ reading · |^Latest · /)).toBeNull();
  });
});

import { act } from "@testing-library/react";
import { setUserFormatPreferences, clearUserFormatPreferences } from "@/lib/utils";
it("updates a mounted short-day tile across account order and year", () => {
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
  setUserFormatPreferences({ country: "GB", timezone: "UTC" });
  try {
    renderWith([], [{ ...readings[0], measured_at: "2025-08-25T12:00:00Z" }]);
    expect(screen.getByText(/25 Aug 2025/)).toBeTruthy();
    act(() => setUserFormatPreferences({ country: "US", date_style: "ymd", timezone: "UTC" }));
    expect(screen.getByText(/2025 Aug 25/)).toBeTruthy();
  } finally { act(clearUserFormatPreferences); vi.useRealTimers(); }
});

describe("MeasurementSparklines over rollup buckets", () => {
  afterEach(() => { vi.restoreAllMocks(); });

  const covered: MeasurementDailyResponse["coverage"] = { version: 3, complete: true, rebuilding: false, truncated: false,
    built_through: null, built_at: null };
  const bucket = (metric: string, unit: string, over: Partial<MeasurementDaily> = {}) => ({
    member_id: MEM, metric_type: metric, custom_metric: null, day: new Date().toISOString().slice(0, 10), grain: "day",
    hour: -1, count: 2000, n_total: 2000, excluded_unconvertible: 0, mean: 150, min: 120, max: 180, total: 300000, unit,
    mixed_units: false, unavailable_reason: null, ...over,
  }) as MeasurementDaily;
  const reading = (metric: string, unit: string, value: number, over: Partial<Measurement> = {}) => ({
    ...readings[0], id: `latest-${metric}`, metric_type: metric, unit, value, canonical_value: value, canonical_unit: unit,
    measured_at: new Date().toISOString(), ...over,
  }) as Measurement;

  function renderBuckets({ days, latest = [], latestRefused = false, coverage = covered, index, complete = true, policy }: {
    days: MeasurementDaily[];
    /** null: the read has not landed yet. */
    latest?: Measurement[] | null;
    latestRefused?: boolean | Error;
    coverage?: MeasurementDailyResponse["coverage"];
    /** The page's shared index, already held; `complete`: it is the whole window. */
    index?: Measurement[];
    complete?: boolean;
    policy?: [Measurement, Partial<SeriesSummary>];
  }) {
    const listRaw = vi.spyOn(api, "listMeasurements");
    const readIndex = vi.spyOn(api, "getMeasurementIndex");
    const listLatest = vi.spyOn(api, "listLatestMeasurements");
    const qc = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    qc.setQueryData(tileBucketsKey(FAM, MEM, tileFetchWindow()), { coverage, days });
    if (latest) qc.setQueryData(tileLatestKey(FAM, MEM), latest);
    else if (latestRefused) listLatest.mockRejectedValue(latestRefused === true ? new ApiError(429, "refused") : latestRefused);
    else listLatest.mockReturnValue(new Promise(() => {}));
    if (index) qc.setQueryData(["measurements", FAM, MEM], { complete, readings: index });
    qc.setQueryData(["metric-ranges", FAM, MEM], []);
    if (policy) seedReadingPolicy(qc, FAM, [policy[0]], null, policy[1]);
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthContext.Provider value={auth(null)}>
            <MeasurementSparklines familyId={FAM} memberId={MEM} />
          </AuthContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    return { qc, listRaw, listLatest, readIndex };
  }

  it("heads a dense tile with the newest reading's own pair and skips the raw read", () => {
    const { listRaw, readIndex } = renderBuckets({
      days: [bucket("blood_pressure", "mmHg")],
      latest: [reading("blood_pressure", "mmHg", 118, { value2: 76, canonical_value2: 76 })],
    });

    expect(screen.getByText("118/76")).toBeTruthy();
    expect(screen.queryByText(/^150/)).toBeNull();
    expect(listRaw).not.toHaveBeenCalled();
    expect(readIndex).not.toHaveBeenCalled();
  });

  it("keeps the line, and reads nothing more, when the newest readings are refused", async () => {
    const summary = vi.spyOn(api, "getMeasurementsSummary");
    const day = (ago: number) => new Date(Date.now() - ago * 86_400_000).toISOString().slice(0, 10);
    const { qc, listRaw, listLatest, readIndex } = renderBuckets({
      days: [bucket("weight", "kg", { day: day(1) }), bucket("weight", "kg", { mean: 151 })],
      latest: null,
      latestRefused: true,
    });

    expect(await screen.findByText("Latest reading unavailable")).toBeTruthy();
    expect(screen.getByText("Weight")).toBeTruthy();
    expect(document.querySelector("svg polyline, svg path[d]")).toBeTruthy();
    expect(screen.queryByText(/15[01]/)).toBeNull();
    expect(summary).not.toHaveBeenCalled();

    // Asking again keeps the tiles, and the figure appears once it lands.
    let land = (_: Measurement[]) => {};
    listLatest.mockReturnValue(new Promise((resolve) => { land = resolve; }));
    act(() => { void qc.invalidateQueries({ queryKey: tileLatestKey(FAM, MEM) }); });
    await waitFor(() => expect(listLatest).toHaveBeenCalledTimes(2));
    expect(screen.getByText("Latest reading unavailable")).toBeTruthy();
    land([reading("weight", "kg", 71.5)]);
    expect(await screen.findByText("71.5")).toBeTruthy();
    expect(listRaw).not.toHaveBeenCalled();
    expect(readIndex).not.toHaveBeenCalled();
  });

  it("asks again after a minute when the server names no wait", async () => {
    // Midday: past midnight UTC the window is a new one, and the index is read for it.
    vi.useFakeTimers({ now: Date.parse("2026-06-15T12:00:00Z") });
    try {
      const { listLatest, readIndex } = renderBuckets({ days: [bucket("weight", "kg")], latest: null, latestRefused: true });
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(listLatest).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(60_100); });
      expect(listLatest).toHaveBeenCalledTimes(2);
      expect(readIndex).not.toHaveBeenCalled();

      // A next try that is lost, not refused, reads the index; the tiles stay meanwhile.
      readIndex.mockReturnValue(new Promise(() => {}));
      listLatest.mockRejectedValue(new NetworkError("timed out"));
      await act(async () => { await vi.advanceTimersByTimeAsync(60_100); });
      expect(listLatest).toHaveBeenCalledTimes(3);
      expect(screen.getByText("Latest reading unavailable")).toBeTruthy();
      expect(readIndex).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("asks again when the server says", async () => {
    vi.useFakeTimers();
    try {
      const { listLatest } = renderBuckets({
        days: [bucket("weight", "kg")], latest: null,
        latestRefused: new ApiError(429, "refused", undefined, true, undefined, 20),
      });
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      await act(async () => { await vi.advanceTimersByTimeAsync(19_000); });
      expect(listLatest).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(1_100); });
      expect(listLatest).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("starts no retries while an index is held", async () => {
    vi.useFakeTimers();
    try {
      const { listLatest } = renderBuckets({
        days: [bucket("weight", "kg")], latest: null, latestRefused: true, index: [reading("weight", "kg", 71.5)],
      });
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      await act(async () => { await vi.advanceTimersByTimeAsync(180_000); });
      expect(listLatest).toHaveBeenCalledTimes(1);
      expect(screen.getByText("71.5")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps a held index heading the tiles, and up to date, when the newest readings are refused", async () => {
    const { qc, readIndex } = renderBuckets({
      days: [bucket("weight", "kg")], latest: null, latestRefused: true, index: [reading("weight", "kg", 71.5)],
    });
    await waitFor(() => expect(qc.getQueryState(tileLatestKey(FAM, MEM))?.status).toBe("error"));
    expect(screen.getByText("71.5")).toBeTruthy();

    // A write is read again, so the replaced figure does not stay.
    vi.spyOn(api, "getMeasurementsDaily").mockResolvedValue({ coverage: covered, days: [bucket("weight", "kg")] } as Awaited<ReturnType<typeof api.getMeasurementsDaily>>);
    readIndex.mockResolvedValue({ complete: true, readings: [reading("weight", "kg", 80.5)] });
    act(() => { void qc.invalidateQueries({ queryKey: ["measurements", FAM, MEM] }); });
    expect(await screen.findByText("80.5")).toBeTruthy();
    expect(screen.queryByText("71.5")).toBeNull();
    expect(screen.queryByText("Latest reading unavailable")).toBeNull();
  });

  it.each([
    ["a lost connection", new NetworkError("timed out")],
    ["a server fault", new ApiError(500, "fault")],
    ["a missing rate-limit store", new ApiError(503, "down", { code: "security_store_unavailable" })],
  ])("falls back to the index after %s", async (_name, error) => {
    vi.spyOn(api, "getMeasurementIndex").mockResolvedValue({ complete: false, readings: [reading("weight", "kg", 71.5)] });
    const { qc, listRaw, listLatest, readIndex } = renderBuckets({ days: [bucket("weight", "kg")], latest: null, latestRefused: error });
    await waitFor(() => expect(readIndex).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("71.5")).toBeTruthy();
    expect(listRaw).not.toHaveBeenCalled();

    // That figure stays when the next try is refused.
    listLatest.mockRejectedValue(new ApiError(429, "refused"));
    act(() => { void qc.invalidateQueries({ queryKey: tileLatestKey(FAM, MEM) }); });
    await waitFor(() => expect(qc.getQueryState(tileLatestKey(FAM, MEM))?.errorUpdateCount).toBe(2));
    expect(screen.getByText("71.5")).toBeTruthy();
    expect(screen.queryByText("Latest reading unavailable")).toBeNull();
  });

  it("never replaces a figure it has with a later refusal", async () => {
    const { qc, listLatest } = renderBuckets({ days: [bucket("weight", "kg")], latest: [reading("weight", "kg", 71.5)] });
    listLatest.mockRejectedValue(new ApiError(429, "refused"));
    act(() => { void qc.invalidateQueries({ queryKey: tileLatestKey(FAM, MEM) }); });
    await waitFor(() => expect(qc.getQueryState(tileLatestKey(FAM, MEM))?.status).toBe("error"));
    expect(screen.getByText("71.5")).toBeTruthy();
  });

  it("states no date for a one-day line when the newest readings are refused", async () => {
    renderBuckets({ days: [bucket("weight", "kg")], latest: null, latestRefused: true });
    expect(await screen.findByText("Latest reading unavailable")).toBeTruthy();
    expect(screen.queryByText(/1 reading|Latest ·/)).toBeNull();
  });

  it("keeps the raw tiles and skips the latest read while the cache is incomplete", () => {
    const { listLatest } = renderBuckets({
      days: [],
      coverage: { ...covered, complete: false },
      index: [reading("weight", "kg", 71.5)],
    });

    expect(screen.getByText("71.5")).toBeTruthy();
    expect(listLatest).not.toHaveBeenCalled();
  });

  it("draws a dense two-scale custom series from the buckets, each scale under its own newest reading", () => {
    const grip = (unit: string, value: number, ago: number) => reading("other", unit, value,
      { id: `${unit}-${ago}`, custom_metric: "Grip", canonical_status: "custom", measured_at: new Date(Date.now() - ago * 1000).toISOString() });
    const { listRaw, listLatest } = renderBuckets({
      days: [bucket("other", "kg", { custom_metric: "Grip" }), bucket("other", "lb", { custom_metric: "Grip" })],
      index: [grip("lb", 3, 9), grip("kg", 400, 3), grip("lb", 4, 2), grip("kg", 500, 1)],
      complete: false,
    });

    expect(screen.getByText("500")).toBeTruthy();
    expect(screen.getByText("4")).toBeTruthy();
    expect(screen.queryByText(/^(400|3)$/)).toBeNull();
    expect(listLatest).not.toHaveBeenCalled();
    expect(listRaw).not.toHaveBeenCalled();
  });

  it("reads a dense window raw only when its buckets cannot draw it", async () => {
    vi.spyOn(api, "listMeasurements").mockResolvedValue([reading("weight", "kg", 71.5), reading("weight", "kg", 72.5, { id: "next" })]);
    const { listRaw } = renderBuckets({
      days: [], coverage: { ...covered, complete: false }, index: [reading("weight", "kg", 72.5)], complete: false,
    });

    expect(await screen.findByText("72.5")).toBeTruthy();
    expect(listRaw).toHaveBeenCalledTimes(1);
  });

  it("still shows each latest figure when neither the buckets nor the raw window answer", async () => {
    const refused = new ApiError(422, "too large", { code: "raw_window_too_large" });
    const raw = vi.spyOn(api, "listMeasurements").mockRejectedValue(refused);
    const steps = reading("steps", "steps", 200);
    const { qc } = renderBuckets({
      days: [bucket("weight", "kg"), bucket("weight", "kg", { day: "2026-09-02" })], coverage: { ...covered, complete: false },
      index: [reading("weight", "kg", 71.5, { id: "older", measured_at: new Date(Date.now() - 60_000).toISOString() }), reading("weight", "kg", 72.5), steps],
      complete: false,
      policy: [steps, { daily_totals: summaryCase("cumulative_steps").daily_totals }],
    });

    expect(await screen.findByText("72.5")).toBeTruthy();
    expect(screen.getByText("80")).toBeTruthy(); // the account day's steps, from the summary
    // Buckets that cannot be trusted draw nothing, and part of a series is no count of it.
    expect(document.querySelector("svg polyline")).toBeNull();
    expect(screen.queryByText(/1 reading/)).toBeNull();

    // Asking for the raw window again does not take the tiles away meanwhile.
    raw.mockReturnValue(new Promise(() => {}));
    act(() => { void qc.invalidateQueries({ queryKey: tileRawKey(FAM, MEM) }); });
    await waitFor(() => expect(raw).toHaveBeenCalledTimes(2));
    expect(screen.getByText("72.5")).toBeTruthy();
  });

  it("keeps a sparse person's lines while a busy server refuses the index, and asks again", async () => {
    vi.useFakeTimers();
    try {
      vi.spyOn(api, "getMeasurementIndex").mockRejectedValue(new ApiError(429, "refused"));
      const { listRaw, readIndex } = renderBuckets({ days: [bucket("weight", "kg", { count: 3 })] });
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(screen.getByText("Weight")).toBeTruthy();
      expect(screen.getByText("Latest reading unavailable")).toBeTruthy();
      expect(listRaw).not.toHaveBeenCalled();

      readIndex.mockResolvedValue({ complete: true, readings: [reading("weight", "kg", 72.5)] });
      await act(async () => { await vi.advanceTimersByTimeAsync(60_100); });
      expect(screen.getByText("72.5")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps the line of a series the newest readings do not reach", async () => {
    // Too many readings to read at all: the index answers with the newest 50, all heart rate.
    const tooMany = new ApiError(422, "too large", { code: "raw_window_too_large" });
    vi.spyOn(api, "getMeasurementIndex").mockRejectedValue(tooMany);
    vi.spyOn(api, "listMeasurements").mockResolvedValue([reading("heart_rate", "bpm", 61)]);
    renderBuckets({
      days: [bucket("heart_rate", "bpm"), bucket("weight", "kg"), bucket("weight", "kg", { day: "2026-09-02" })],
      latest: null, latestRefused: new NetworkError("timed out"),
    });

    expect(await screen.findByText("61")).toBeTruthy();
    expect(screen.getByText("Weight")).toBeTruthy();
    expect(screen.getAllByText("Latest reading unavailable")).toHaveLength(1);
  });

  it("says the readings are unavailable when a busy server refuses the index and no bucket can draw", async () => {
    vi.spyOn(api, "getMeasurementIndex").mockRejectedValue(new ApiError(429, "refused"));
    const { listRaw } = renderBuckets({ days: [], coverage: { ...covered, complete: false } });

    expect(await screen.findByText("Latest readings unavailable. Trying again shortly.")).toBeTruthy();
    expect(listRaw).not.toHaveBeenCalled();
  });

  it("names the unit, not a total, when a dense series' newest reading needs review", async () => {
    vi.spyOn(api, "listMeasurements").mockRejectedValue(new NetworkError("timed out"));
    renderBuckets({
      days: [], coverage: { ...covered, complete: false }, complete: false,
      index: [reading("weight", "cups", 3, { canonical_status: "unconvertible", canonical_value: null, canonical_unit: null })],
    });

    expect(await screen.findByText("Latest unavailable. Unit needs review.")).toBeTruthy();
  });

  it("keeps its tiles when a refresh of the buckets fails", async () => {
    const { qc, listRaw, readIndex } = renderBuckets({ days: [bucket("weight", "kg")], latest: [reading("weight", "kg", 71.5)] });
    vi.spyOn(api, "getMeasurementsDaily").mockRejectedValue(new NetworkError("timed out"));
    const key = tileBucketsKey(FAM, MEM, tileFetchWindow());
    act(() => { void qc.invalidateQueries({ queryKey: key }); });
    await waitFor(() => expect(qc.getQueryState(key)?.status).toBe("error"));

    expect(screen.getByText("71.5")).toBeTruthy();
    expect(readIndex).not.toHaveBeenCalled();
    expect(listRaw).not.toHaveBeenCalled();
  });

  it("shows a daily total from the account-day summary, never the UTC bucket", () => {
    const steps = reading("steps", "steps", 200);
    renderBuckets({
      days: [bucket("steps", "steps", { total: 9000 })],
      latest: [steps],
      policy: [steps, { daily_totals: summaryCase("cumulative_steps").daily_totals }],
    });

    expect(screen.getByText(/\b80\b/)).toBeTruthy();
    expect(screen.queryByText(/9,?000/)).toBeNull();
  });

  it("asks for the policy of the shown tiles only", async () => {
    const summary = vi.spyOn(api, "getMeasurementsSummary").mockResolvedValue([]);
    const names = Array.from({ length: 7 }, (_, i) => `Series ${i}`);
    renderBuckets({
      days: names.map((n) => bucket("other", "score", { custom_metric: n })),
      latest: names.map((n) => reading("other", "score", 5, { custom_metric: n })),
    });

    await waitFor(() => expect(summary).toHaveBeenCalledTimes(5));
  });

  it("shows no figure until the exact daily total has landed", () => {
    vi.spyOn(api, "getMeasurementsSummary").mockReturnValue(new Promise(() => {}));
    renderBuckets({ days: [bucket("steps", "steps", { total: 9000 })], latest: [reading("steps", "steps", 200)] });

    expect(screen.getByText("—")).toBeTruthy();
    expect(screen.queryByText(/9,?000/)).toBeNull();
    expect(screen.queryByText(/^200/)).toBeNull();
  });

  it("says the daily total is unavailable when its summary fails, rather than a dash forever", async () => {
    vi.spyOn(api, "getMeasurementsSummary").mockRejectedValue(new Error("summary failed"));
    renderBuckets({ days: [bucket("steps", "steps", { total: 9000 })], latest: [reading("steps", "steps", 200)] });

    expect(await screen.findByText("Latest total unavailable in this window")).toBeTruthy();
    expect(screen.queryByText("—")).toBeNull();
    expect(screen.queryByText(/9,?000/)).toBeNull();
  });

  it("keeps cached raw tiles on screen until the latest read lands", () => {
    renderBuckets({ days: [bucket("weight", "kg")], latest: null, index: [reading("weight", "kg", 71.5)] });

    expect(screen.getByText("71.5")).toBeTruthy();
  });

  it("takes a raw tile's daily total from the summary, since a decimated payload undercounts it", () => {
    const steps = reading("steps", "steps", 200);
    renderBuckets({
      days: [],
      coverage: { ...covered, complete: false },
      index: [steps],
      policy: [steps, { daily_totals: { total: 7254 } as SeriesSummary["daily_totals"] }],
    });

    expect(screen.getByText(/7,?254/)).toBeTruthy();
    expect(screen.queryByText(/^200/)).toBeNull();
  });

  it("keeps a raw tile's own daily total when no summary answers", () => {
    vi.spyOn(api, "getMeasurementsSummary").mockRejectedValue(new Error("summary failed"));
    renderBuckets({ days: [], coverage: { ...covered, complete: false }, index: [reading("steps", "steps", 200)] });

    expect(screen.getByText(/^200/)).toBeTruthy();
  });

  it("counts one source when a phone and a cloud wearable both report the day", () => {
    vi.spyOn(api, "getMeasurementsSummary").mockRejectedValue(new Error("summary failed"));
    const phone = { ...reading("steps", "steps", 9000), id: "phone", source: "health_app" as const, source_app: null };
    const ring = { ...reading("steps", "steps", 8000), id: "ring", source: "device" as const, source_app: "Oura" };
    renderBuckets({ days: [], coverage: { ...covered, complete: false }, index: [phone, ring] });

    expect(screen.getByText(/^8,?000/)).toBeTruthy();
  });
});
