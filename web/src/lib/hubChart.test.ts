import { describe, expect, it } from "vitest";
import type { HubTile, SeriesPayload, TileResult } from "@/lib/hubTypes";
import {
  refLabel,
  resolvedWindowDates,
  windowToday,
  resultWindowMs,
  seriesAxisTitle,
  seriesCaptions,
  seriesToChartPoints,
  splitAtGaps,
  tileHeading,
} from "./hubChart";

const series = (over: Record<string, unknown>): SeriesPayload =>
  ({
    ref: { domain: "measurement", key: "weight", field: "value" },
    label: "Weight",
    unit: "kg",
    axis: "left",
    grain: "raw",
    cumulative: false,
    points: [],
    total_count: null,
    excluded: 0,
    fallback_reason: null,
    ...over,
  }) as SeriesPayload;

describe("windowToday", () => {
  const window = { start: "2026-10-01T00:00:00Z", end: "2026-10-30T23:30:00Z" };
  const now = new Date("2026-11-05T12:00:00Z");
  it("is a preset's last day in the hub's zone, and the clock's day for custom dates", () => {
    expect(windowToday({ ...window, preset: "30d" }, "Asia/Tokyo", now)).toBe("2026-10-31");
    expect(windowToday({ ...window, preset: null }, "UTC", now)).toBe("2026-11-05");
  });
});

describe("resolvedWindowDates", () => {
  it.each([
    ["Europe/Zurich", "2025-12-31T23:00:00Z", "2026-01-31T22:59:59.999999Z", "2026-01-01", "2026-01-31"],
    ["America/New_York", "2026-03-01T05:00:00Z", "2026-04-01T03:59:59.999999Z", "2026-03-01", "2026-03-31"],
    ["Pacific/Kiritimati", "2025-12-31T10:00:00Z", "2026-01-31T09:59:59.999999Z", "2026-01-01", "2026-01-31"],
    ["UTC", "2026-01-01T00:00:00Z", "2026-01-01T23:59:59.999999Z", "2026-01-01", "2026-01-01"],
  ])("recovers calendar dates in the resolver's %s timezone", (timeZone, start, end, startDate, endDate) => {
    expect(resolvedWindowDates({ start, end, preset: null }, timeZone)).toEqual({ start: startDate, end: endDate });
  });
});

describe("seriesToChartPoints", () => {
  it("maps a measurement series onto its own metric", () => {
    const [p] = seriesToChartPoints(series({ points: [{ t: "2026-09-01T08:00:00Z", v: 82 }] }), "m1");
    expect(p).toMatchObject({ metric_type: "weight", custom_metric: null, unit: "kg", value: 82, member_id: "m1" });
    expect(p.bucketMin).toBeUndefined();
  });

  it("keeps a custom metric's name and a bucket's exact extremes", () => {
    const [p] = seriesToChartPoints(
      series({
        ref: { domain: "measurement", key: "other:mood", field: "value" },
        grain: "day",
        points: [{ t: "2026-09-01T12:00:00Z", v: 3, lo: 2, hi: 4, n: 3 }],
      }),
      "m1",
    );
    expect(p).toMatchObject({ metric_type: "other", custom_metric: "mood", bucketMin: 2, bucketMax: 4, bucketCount: 3 });
  });

  it("drops empty points and never shades a cumulative total", () => {
    const pts = seriesToChartPoints(
      series({
        grain: "day",
        cumulative: true,
        points: [
          { t: "2026-09-01T12:00:00Z", v: null },
          { t: "2026-09-02T12:00:00Z", v: 9000, lo: 0, hi: 900, n: 40 },
        ],
      }),
      "m1",
    );
    expect(pts).toHaveLength(1);
    expect(pts[0].bucketMin).toBeUndefined();
  });

  it("labels a non-measurement series by its own name", () => {
    const [p] = seriesToChartPoints(
      series({
        ref: { domain: "sleep", key: "night", field: "duration" },
        label: "Sleep",
        points: [{ t: "2026-09-01T12:00:00Z", v: 7.5 }],
      }),
      "m1",
    );
    expect(p).toMatchObject({ metric_type: "other", custom_metric: "Sleep" });
  });
});

describe("splitAtGaps", () => {
  const days = (...iso: string[]) => iso.map((d) => ({ t: `${d}T12:00:00Z` }));

  it("breaks a daily series where a day is missing", () => {
    const runs = splitAtGaps(days("2026-09-01", "2026-09-02", "2026-09-05", "2026-09-06"), "day");
    expect(runs.map((r) => r.length)).toEqual([2, 2]);
  });

  it("breaks an hourly series at a two-hour hole", () => {
    const runs = splitAtGaps(
      [{ t: "2026-09-01T01:00:00Z" }, { t: "2026-09-01T02:00:00Z" }, { t: "2026-09-01T05:00:00Z" }],
      "hour",
    );
    expect(runs.map((r) => r.length)).toEqual([2, 1]);
  });

  it("never splits raw readings", () => {
    expect(splitAtGaps(days("2026-01-01", "2026-06-01"), "raw")).toHaveLength(1);
  });
});

describe("labels", () => {
  it("names a series ref the way the rest of the app does", () => {
    expect(refLabel({ domain: "measurement", key: "blood_pressure" })).toBe("Blood pressure");
    expect(refLabel({ domain: "measurement", key: "other:resting_heart_rate" })).toBe("Resting heart rate");
  });

  it("titles a tile from its own title, then its data, then its kind", () => {
    const stat = {
      id: "t1",
      kind: "stat",
      title: null,
      ref: { domain: "measurement", key: "weight" },
    } as unknown as HubTile;
    expect(tileHeading({ ...stat, title: "My weight" } as HubTile)).toBe("My weight");
    expect(tileHeading(stat)).toBe("Weight");
    // a stat names its own series (a supplement's name, not its id).
    const intakes = {
      id: "t4",
      kind: "stat",
      title: null,
      ref: { domain: "supplement", key: "8d0f5c2a-1111-4000-8000-000000000001", field: "intakes" },
    } as unknown as HubTile;
    expect(tileHeading(intakes, { stat: { stat: "count", label: "Metformin", n: 30 } } as unknown as TileResult)).toBe(
      "Metformin",
    );
    const overlay = { id: "t2", kind: "overlay", title: null } as unknown as HubTile;
    expect(
      tileHeading(overlay, {
        series: { series: [series({ label: "Weight" }), series({ label: "Steps" })], markers: [] },
      } as unknown as TileResult),
    ).toBe("Weight & Steps");
    expect(tileHeading({ id: "t3", kind: "glucose", title: null } as unknown as HubTile)).toBe(
      "Glucose (time in range)",
    );
  });

  it("titles an axis with each series' unit", () => {
    expect(seriesAxisTitle([{ label: "Weight", unit: "kg" }])).toBe("Weight (kg)");
    expect(seriesAxisTitle([{ label: "Mood", unit: null }, { label: "Energy", unit: null }])).toBe("Mood · Energy");
  });

  it("says what a fallback or an excluded lab result did to the chart", () => {
    expect(seriesCaptions([{ fallback_reason: "rebuilding", excluded: 0 }], 14)).toEqual([
      "Rebuilding history — showing the last 14 days of readings while the summary is prepared.",
    ]);
    expect(seriesCaptions([{ fallback_reason: null, excluded: 2 }], 90)).toEqual([
      "2 results in a unit that couldn't be converted were left out.",
    ]);
    expect(seriesCaptions([{ fallback_reason: "nonsense", excluded: 1 }], 90)).toEqual([
      "1 result in a unit that couldn't be converted was left out.",
    ]);
    // The resolver answered a refused raw window from its hour buckets.
    expect(seriesCaptions([{ fallback_reason: "raw-too-large", excluded: 0, grain: "hour" }], 14)).toEqual([
      "Too many readings to chart individually — showing hourly summaries.",
    ]);
  });

  it("reads the window actually used", () => {
    expect(
      resultWindowMs({ window: { start: "2026-09-01T00:00:00Z", end: "2026-09-02T00:00:00Z" } } as TileResult),
    ).toEqual({
      startMs: Date.parse("2026-09-01T00:00:00Z"),
      endMs: Date.parse("2026-09-02T00:00:00Z"),
    });
  });
});
