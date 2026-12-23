import { FeatureFlagProvider } from "@/lib/featureFlags";
import { sessionEpoch } from "@/lib/api";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { demoFeatureFlags, demoMe, demoUnit } from "../../.storybook/withApp";
import { formatLabValue, PER_POINT_RANGES_SPOKEN, RANGES_DIFFER_NOTE, SOME_SUGGESTED_NOTE } from "@/lib/labs";
import type { TimeRangeSel } from "@/lib/timeRange";
import type { Measurement } from "@/lib/types";
import { setUserTimeZone } from "@/lib/utils";
import { UnitContext } from "@/providers/UnitProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { LabTrendBox } from "./LabResultsCard";
import { MeasurementChart } from "./MeasurementChart";
import { completeHistoryOf } from "@/lib/historyPage";
import { formatDate } from "@/lib/utils";

afterEach(() => { cleanup(); localStorage.clear(); });

it("shows converted HbA1c with the included source point's stored override flag", () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), "f"], demoFeatureFlags);
  qc.setQueryData(["lab-trend", "f", "m", "hba1c"], completeHistoryOf([
    { panel_id: "excluded", collected_on: "2026-10-15", value: 1, unit: "bananas", flag: "normal" },
    { panel_id: "p", collected_on: "2026-10-16", value: 62, unit: "mmol/mol",
      ref_low: 20, ref_high: 100, flag: "critical_low" },
  ]));
  render(<QueryClientProvider client={qc}><MemoryRouter>
    <AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false,
      login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {},
      logout: () => {}, refreshUser: async () => {} }}>
    <UnitContext.Provider value={{units: [demoUnit], activeUnit: {...demoUnit, id: "f"}, setActiveUnitId: () => {}}}><FeatureFlagProvider>
      <LabTrendBox familyId="f" memberId="m" present={["hba1c"]}
        analyteLabel={() => "HbA1c"} range={{ preset: "all" }} numberLocale="en-GB" />
    </FeatureFlagProvider></UnitContext.Provider></AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>);
  expect(screen.getByText("7.8")).toBeTruthy();
  expect(screen.getByText("Critical low")).toBeTruthy();
  expect(screen.queryByText("Normal")).toBeNull();
  expect(screen.getByText(/1 result in another unit is not shown/)).toBeTruthy();
});

it.each([
  { units: ["mg/L", "ug/L"], count: 1, unit: "ug/L", excluded: true },
  { units: [" MG/L", "mg/l"], count: 2, unit: "mg/l", excluded: false },
  { units: [null, null], count: 2, unit: null, excluded: false },
  { units: ["mg/L", null], count: 1, unit: null, excluded: true },
  { units: ["mg/L", "ug/L", "ug/L"], count: 2, unit: "ug/L", excluded: true },
  { units: ["mg/L", null, null], count: 2, unit: null, excluded: true },
])("plots $count custom results in $unit for $units", ({ units, count, unit, excluded }) => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), "f"], demoFeatureFlags);
  // Deliberately newest first: the axis must follow dates, not response order.
  qc.setQueryData(["lab-trend", "f", "m", "custom"], completeHistoryOf(units.map((unit, i) => ({
    id: `r${i}`, panel_id: `p${i}`, collected_on: `2026-10-${14 + i}`, value: i + 1, unit, flag: "high",
    ref_low: i === 0 ? 100 : null, ref_high: i === 0 ? 200 : null,
  })).reverse()));
  render(<QueryClientProvider client={qc}><MemoryRouter>
    <AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false,
      login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {},
      logout: () => {}, refreshUser: async () => {} }}>
    <UnitContext.Provider value={{units: [demoUnit], activeUnit: {...demoUnit, id: "f"}, setActiveUnitId: () => {}}}><FeatureFlagProvider>
    <LabTrendBox familyId="f" memberId="m" present={["custom"]}
      analyteLabel={() => "Custom"} range={{ preset: "all" }} numberLocale="en-GB" />
    </FeatureFlagProvider></UnitContext.Provider></AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>);
  const note = screen.queryByText("1 result in another unit is not shown.");
  expect(!!note).toBe(excluded);
  if (count === 1) {
    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.getByText("2")).toBeTruthy();
    expect(screen.getByText("High")).toBeTruthy();
    if (unit) expect(screen.getByText(unit)).toBeTruthy();
  } else {
    const label = screen.getByRole("img").getAttribute("aria-label");
    expect(label).toContain("2 points");
    if (excluded) {
      expect(label).toContain(unit ? `Values 2 ${unit} to 3 ${unit}.` : "Values 2 to 3.");
      expect(screen.queryByText(/reference range/)).toBeNull();
    }
  }
});

it.each([false, true])("breaks same-date custom-unit ties by panel ID (reversed: %s)", (reversed) => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), "f"], demoFeatureFlags);
  const source = [
    { panel_id: "f0000000-0000-4000-8000-000000000001", collected_on: "2026-10-16",
      value: 1, unit: "mg/L", flag: "high" },
    { panel_id: "90000000-0000-4000-8000-000000000002", collected_on: "2026-10-16",
      value: 2, unit: "ug/L", flag: "low" },
  ];
  qc.setQueryData(["lab-trend", "f", "m", "custom"], completeHistoryOf(reversed ? [...source].reverse() : source));
  render(<QueryClientProvider client={qc}><MemoryRouter>
    <AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false,
      login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {},
      logout: () => {}, refreshUser: async () => {} }}>
    <UnitContext.Provider value={{units: [demoUnit], activeUnit: {...demoUnit, id: "f"}, setActiveUnitId: () => {}}}><FeatureFlagProvider>
      <LabTrendBox familyId="f" memberId="m" present={["custom"]}
        analyteLabel={() => "Custom"} range={{ preset: "all" }} numberLocale="en-GB" />
    </FeatureFlagProvider></UnitContext.Provider></AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>);
  expect(screen.getByText("mg/L")).toBeTruthy();
  expect(screen.getByText("1")).toBeTruthy();
  expect(screen.getByText("High")).toBeTruthy();
  expect(screen.queryByText("Low")).toBeNull();
  expect(screen.getByText("1 result in another unit is not shown.")).toBeTruthy();
});

it("keeps 62.5 axis ticks on chartAxis while formatting lab readings as whole mmol/mol", () => {
  const data = [62.5, 64.5].map((value, i) => ({
    id: String(i), member_id: "m", metric_type: "other", custom_metric: "hba1c",
    value, unit: "mmol/mol", measured_at: `2026-10-${15 + i}T12:00:00Z`,
  })) as Measurement[];
  render(<MeasurementChart data={data} range={{ preset: "all" }} showControls={false}
    yDomain={[62.5, 64.5]} refLow={null} refHigh={null}
    formatValueIncludesUnit={false} formatAxisTick={null}
    formatValue={(v) => formatLabValue("hba1c", v, "mmol/mol", "en-GB")} />);
  expect(screen.getByText(/^62\.50?$/)).toBeTruthy();
  expect(screen.getByRole("img").getAttribute("aria-label")).toContain("63 mmol/mol");
});

it("formats lab tooltips and reference captions with the reading formatter", () => {
  const data = [1.005, 1.2].map((value, i) => ({
    id: String(i), member_id: "m", metric_type: "other", custom_metric: "ldl",
    value, unit: "mmol/L", measured_at: `2026-10-${15 + i}T12:00:00Z`,
  })) as Measurement[];
  const { container } = render(<MeasurementChart data={data} range={{ preset: "all" }} discrete
    showControls={false} refLow={0.845} refHigh={1.005} refLabel="reference range"
    formatValueIncludesUnit={false} formatAxisTick={null}
    formatValue={(v) => formatLabValue("ldl", v, "mmol/L", "en-GB")} />);
  expect([...container.querySelectorAll("title")].some((el) => el.textContent?.startsWith("1.01 mmol/L ·"))).toBe(true);
  expect(screen.getByText(/reference range 0\.85–1\.01/)).toBeTruthy();
  expect(screen.getByText(/^Latest 1\.2 mmol\/L ·/)).toBeTruthy();
});

it("keeps units supplied by existing duration formatters from appearing twice", () => {
  const data = [7.5, 8].map((value, i) => ({
    id: String(i), member_id: "m", metric_type: "other", custom_metric: "sleep",
    value, unit: "h", measured_at: `2026-10-${15 + i}T12:00:00Z`,
  })) as Measurement[];
  const { container } = render(<MeasurementChart data={data} range={{ preset: "all" }} discrete
    showControls={false} refLow={null} refHigh={null} formatValue={(v) => `${v} hours`} />);
  expect([...container.querySelectorAll("title")].some((el) => el.textContent?.startsWith("7.5 hours ·"))).toBe(true);
});


it("uses German device punctuation for lab ticks independently of whole-number readings", () => {
  const original = Number.prototype.toLocaleString;
  const device = vi.spyOn(Number.prototype, "toLocaleString").mockImplementation(function (this: number, locale, options) {
    return original.call(this, locale ?? "de-DE", options);
  });
  try {
    const data = [62.5, 64.5].map((value, i) => ({ id: String(i), member_id: "m", metric_type: "other", custom_metric: "hba1c",
      value, unit: "mmol/mol", measured_at: `2026-10-${15 + i}T12:00:00Z` })) as Measurement[];
    render(<MeasurementChart data={data} range={{ preset: "all" }} showControls={false}
      yDomain={[62.5, 64.5]} refLow={null} refHigh={null} formatValueIncludesUnit={false} formatAxisTick={null}
      formatValue={(v) => formatLabValue("hba1c", v, "mmol/mol", "de-DE")} />);
    expect(screen.getByText(/^62,50?$/)).toBeTruthy();
    expect(screen.getByRole("img").getAttribute("aria-label")).toContain("63 mmol/mol");
  } finally { device.mockRestore(); }
});

// One report's range is never drawn over another report's results.
function renderTrend(items: Record<string, unknown>[], range: TimeRangeSel | null = { preset: "all" }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), "f"], demoFeatureFlags);
  qc.setQueryData(["lab-trend", "f", "m", "potassium"], completeHistoryOf(items.map((item, i) => ({
    id: `r${i}`, panel_id: `p${i}`, collected_on: `2026-10-${14 + i}`, unit: "mmol/L", flag: "normal", ...item,
  }))));
  return render(<QueryClientProvider client={qc}><MemoryRouter>
    <AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false,
      login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {},
      logout: () => {}, refreshUser: async () => {} }}>
    <UnitContext.Provider value={{units: [demoUnit], activeUnit: {...demoUnit, id: "f"}, setActiveUnitId: () => {}}}><FeatureFlagProvider>
      <LabTrendBox familyId="f" memberId="m" present={["potassium"]}
        analyteLabel={() => "Potassium"} range={range ?? undefined} numberLocale="en-GB" />
    </FeatureFlagProvider></UnitContext.Provider></AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>);
}
const bandRects = (container: HTMLElement) => container.querySelectorAll('rect[class="fill-success/10"]');
const whiskers = (container: HTMLElement) => container.querySelectorAll('[data-testid="point-range"]');

// A lone result shows its collection date, never "on Date unavailable".
it("dates a single result's value card", () => {
  renderTrend([{ value: 4.1, ref_low: 3.5, ref_high: 5.1, ref_source: "report" }]);
  expect(screen.getByText(`on ${formatDate("2026-10-14")}`)).toBeTruthy();
  expect(screen.queryByText(/Date unavailable/)).toBeNull();
});

it("shows each result with its own range when the reports' ranges differ", () => {
  const { container } = renderTrend([
    { value: 4.1, ref_low: 3.5, ref_high: 5.1, ref_source: "report" },
    { value: 4.4, ref_low: 3.6, ref_high: 5.2, ref_source: "report" },
  ]);
  expect(bandRects(container)).toHaveLength(0);
  expect(whiskers(container)).toHaveLength(2);
  expect(screen.getByText(RANGES_DIFFER_NOTE)).toBeTruthy();
  expect(screen.queryByText(SOME_SUGGESTED_NOTE)).toBeNull();
  expect(screen.getByRole("img").getAttribute("aria-label")).toContain(PER_POINT_RANGES_SPOKEN);
});

it("keeps one band, and no note, when every result shares one range", () => {
  const { container } = renderTrend([
    { value: 4.1, ref_low: 3.5, ref_high: 5.1, ref_source: "report" },
    { value: 4.4, ref_low: 3.5, ref_high: 5.1 },
  ]);
  expect(bandRects(container)).toHaveLength(1);
  expect(whiskers(container)).toHaveLength(0);
  expect(container.innerHTML).not.toContain("Date unavailable");
  expect(screen.getByText(/^reference range 3\.5–5\.1 mmol\/L$/)).toBeTruthy();
  expect(screen.queryByText(RANGES_DIFFER_NOTE)).toBeNull();
});

it("calls a band built from our suggestion a suggested range", () => {
  const { container } = renderTrend([
    { value: 4.1, ref_low: 3.5, ref_high: 5.1, ref_source: "suggested" },
    { value: 4.4, ref_low: 3.5, ref_high: 5.1, ref_source: "suggested" },
  ]);
  expect(bandRects(container)).toHaveLength(1);
  expect(screen.getByText(/^suggested range 3\.5–5\.1 mmol\/L$/)).toBeTruthy();
  expect(screen.queryByText(/^reference range/)).toBeNull();
});

it("says some ranges are suggested when a suggested range sits beside the report's", () => {
  const { container } = renderTrend([
    { value: 4.1, ref_low: 3.5, ref_high: 5.1, ref_source: "suggested" },
    { value: 4.4, ref_low: 3.5, ref_high: 5.1, ref_source: "report" },
  ]);
  expect(bandRects(container)).toHaveLength(0);
  expect(whiskers(container)).toHaveLength(2);
  expect(screen.getByText(RANGES_DIFFER_NOTE)).toBeTruthy();
  expect(screen.getByText(SOME_SUGGESTED_NOTE)).toBeTruthy();
});

it("captions per-result ranges that all agree, so the whiskers never go unexplained", () => {
  const { container } = renderTrend([
    { value: 4.1, ref_low: null, ref_high: 5.0, ref_source: "report" },
    { value: 4.4, ref_low: null, ref_high: 5.0, ref_source: "report" },
  ]);
  expect(bandRects(container)).toHaveLength(0);
  expect(whiskers(container)).toHaveLength(2);
  expect(screen.getByText(PER_POINT_RANGES_SPOKEN)).toBeTruthy();
  expect(screen.queryByText(RANGES_DIFFER_NOTE)).toBeNull();
  expect(screen.queryByText(SOME_SUGGESTED_NOTE)).toBeNull();
});

it("counts a result collected today in the default window before noon", () => {
  vi.useFakeTimers({ toFake: ["Date"], now: new Date(2026, 9, 15, 9) });
  try {
    // The oldest result makes a wrong count widen the window to "All".
    renderTrend([{ value: 4.1 }, { value: 4.4 }, { value: 4.2, collected_on: "2026-01-05" }], null);
    expect(screen.queryByText(/Showing all results/)).toBeNull();
  } finally { vi.useRealTimers(); }
});

it("draws the first and last day of a custom range when the account zone is far from the device's", () => {
  vi.stubEnv("TZ", "America/New_York");
  setUserTimeZone("Asia/Tokyo");
  try {
    renderTrend([{ value: 4.1 }, { value: 4.3 }, { value: 4.4 }], { preset: "custom", start: "2026-10-14", end: "2026-10-16" });
    expect(screen.getByRole("img").getAttribute("aria-label")).toContain("3 points");
  } finally { setUserTimeZone(undefined); vi.unstubAllEnvs(); }
});

it.each(["America/New_York", "Pacific/Auckland"])("labels each result with its own collection day and no time in %s", (zone) => {
  setUserTimeZone(zone);
  try {
    const { container } = renderTrend([{ value: 4.1, collected_on: "2026-09-10" }, { value: 4.4, collected_on: "2026-09-19" }]);
    const svg = screen.getByRole("img");
    expect(svg.getAttribute("aria-label")).toContain(`${formatDate("2026-09-10")} to ${formatDate("2026-09-19")}`);
    svg.getBoundingClientRect = () =>
      ({ left: 0, top: 0, right: 600, bottom: 208, width: 600, height: 208, x: 0, y: 0 }) as DOMRect;
    fireEvent.mouseMove(svg, { clientX: 590 });
    const texts = [...container.querySelectorAll("svg text")].map((t) => t.textContent);
    expect(texts).toContain(formatDate("2026-09-19"));
    expect(container.textContent).not.toMatch(/\d:\d\d/);
  } finally { setUserTimeZone(undefined); }
});
