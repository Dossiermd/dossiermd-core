import { describe, expect, it, vi } from "vitest";
import { axisLeftPad, formatTick, niceTicks, tickDecimals, weekOfDayNames } from "./chartAxis";

// TWIN: mirror in Android/iOS MeasurementChart.
describe("niceTicks", () => {
  it("lands on round numbers, not fractions of the data range", () => {
    // The old axis drew max / max/2 / 0 → 14304.4, 7152.2, 0 for a step chart.
    const ticks = niceTicks(320, 14304);
    expect(ticks.every((t) => Number.isInteger(t / 5000) || Number.isInteger(t))).toBe(true);
    expect(ticks).toContain(5000);
    expect(ticks).toContain(10000);
  });

  it("keeps a count metric whole", () => {
    for (const t of niceTicks(0, 9, 4, true)) expect(Number.isInteger(t)).toBe(true);
  });

  it("handles a tight range without collapsing", () => {
    const ticks = niceTicks(3.4, 9.2);
    expect(ticks.length).toBeGreaterThanOrEqual(2);
    expect(Math.min(...ticks)).toBeGreaterThanOrEqual(3.4);
    expect(Math.max(...ticks)).toBeLessThanOrEqual(9.2);
  });

  it("does not drift on fractional steps", () => {
    // 0.1 steps accumulated naively give 0.30000000000000004.
    for (const t of niceTicks(0, 1)) expect(t).toBeCloseTo(Number(t.toFixed(6)), 9);
  });

  it("survives a flat series", () => {
    expect(niceTicks(5, 5)).toEqual([5]);
  });

  it("survives an inverted or non-finite range", () => {
    expect(niceTicks(10, 0).length).toBeGreaterThanOrEqual(2);
    expect(niceTicks(NaN, 1)).toEqual([]);
    expect(niceTicks(0, Infinity)).toEqual([]);
  });

  it("falls back to the extremes when the range is narrower than one step", () => {
    const ticks = niceTicks(1.0001, 1.0002);
    expect(ticks.length).toBeGreaterThanOrEqual(2);
  });
});

describe("tickDecimals", () => {
  it("uses none for whole-number ticks", () => {
    expect(tickDecimals([0, 5000, 10000])).toBe(0);
  });

  it("uses enough to tell neighbouring ticks apart", () => {
    expect(tickDecimals([4, 4.5, 5])).toBeGreaterThanOrEqual(1);
    expect(tickDecimals([0, 0.05, 0.1])).toBeGreaterThanOrEqual(2);
  });
});

describe("formatTick", () => {
  it("groups thousands so a step count is readable", () => {
    expect(formatTick(14000, 0)).toMatch(/14[,. ]?000/);
  });

  it("renders a count without a decimal point", () => {
    expect(formatTick(10000, 0)).not.toContain(".");
  });
});

describe("axisLeftPad", () => {
  it("grows for wide labels so they can't run under the axis title", () => {
    const narrow = axisLeftPad(["0", "5", "9"], true);
    const wide = axisLeftPad(["0", "7,500", "15,000"], true);
    expect(wide).toBeGreaterThan(narrow);
  });

  it("leaves room for the rotated title when there is one", () => {
    expect(axisLeftPad(["100"], true)).toBeGreaterThan(axisLeftPad(["100"], false));
  });

  it("never goes below a sane minimum", () => {
    expect(axisLeftPad([], false)).toBeGreaterThanOrEqual(32);
  });
});


it("uses the German device separator on ticks without applying lab rounding", () => {
  const original = Number.prototype.toLocaleString;
  const device = vi.spyOn(Number.prototype, "toLocaleString").mockImplementation(function (this: number, locale, options) {
    return original.call(this, locale ?? "de-DE", options);
  });
  try {
    const decimals = tickDecimals([62.5, 63.5]);
    expect(formatTick(62.5, decimals)).toBe("62,5");
    expect(device).toHaveBeenCalledWith(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  } finally { device.mockRestore(); }
});

// TWIN: Android TwinLogicTest / iOS NutritionTrendsTests.
describe("weekOfDayNames", () => {
  const at = (iso: string) => Date.parse(iso);
  it("names each account day of a week, across a clock change", () => {
    // London's clocks go back on 25 October 2026.
    const days = weekOfDayNames(at("2026-10-21T23:00:00Z"), at("2026-10-28T23:59:59Z"), "Europe/London");
    expect(days.map((d) => d.name)).toEqual(["T 22", "F 23", "S 24", "S 25", "M 26", "T 27", "W 28"]);
    expect(days[days.length - 1].noon).toBe(at("2026-10-28T12:00:00Z"));
  });
  it("leaves a longer window to the plain date labels", () => {
    expect(weekOfDayNames(at("2026-10-01T00:00:00Z"), at("2026-10-09T23:59:59Z"), "UTC")).toEqual([]);
  });
  it("names only the days whose noon a zoomed window shows", () => {
    expect(weekOfDayNames(at("2026-10-01T13:00:00Z"), at("2026-10-03T13:00:00Z"), "UTC").map((d) => d.name)).toEqual(["F 2", "S 3"]);
  });
});
