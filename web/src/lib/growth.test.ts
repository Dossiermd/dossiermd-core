import { describe, expect, it } from "vitest";

import {
  bandAt,
  estimatePercentile,
  GROWTH_CHARTS,
  monthsBetween,
  percentileLabel,
  type Band,
  type GrowthChartDef,
  type Sex,
} from "./growth";

const weightChart = GROWTH_CHARTS.find((c) => c.metric === "weight") as GrowthChartDef;
const bmiChart = GROWTH_CHARTS.find((c) => c.metric === "bmi") as GrowthChartDef;

describe("GROWTH_CHARTS", () => {
  it("defines the four expected charts with male+female bands", () => {
    expect(GROWTH_CHARTS.map((c) => c.metric)).toEqual(["weight", "height", "head", "bmi"]);
    for (const chart of GROWTH_CHARTS) {
      expect(chart.bands.male.length).toBeGreaterThan(0);
      expect(chart.bands.female.length).toBeGreaterThan(0);
      // Bands ordered p3 < p50 < p97 at every sampled age.
      for (const sex of ["male", "female"] as Sex[]) {
        for (const b of chart.bands[sex]) {
          expect(b.p3).toBeLessThan(b.p50);
          expect(b.p50).toBeLessThan(b.p97);
        }
      }
    }
  });

  it("uses the WHO 0-60m range for growth and CDC 24-240m for BMI", () => {
    expect(weightChart.minMonths).toBe(0);
    expect(weightChart.maxMonths).toBe(60);
    expect(bmiChart.minMonths).toBe(24);
    expect(bmiChart.maxMonths).toBe(240);
  });
});

describe("monthsBetween", () => {
  it("returns 0 for the same day", () => {
    expect(monthsBetween("2020-01-01", "2020-01-01")).toBe(0);
  });

  it("counts whole months across a full year", () => {
    expect(monthsBetween("2020-01-15", "2021-01-15")).toBe(12);
  });

  it("applies a NEGATIVE day fraction — without also decrementing the month", () => {
    // Regression: the month difference was decremented AND a negative day fraction added, so
    // the partial month came off twice and every such age was ~1 month too young.
    const v = monthsBetween("2020-01-15", "2020-07-10");
    // (2020-2020)*12 + (6-0) = 6; + (10-15)/30 = 6 - 0.1666... = 5.8333 (true age 177d ≈ 5.81mo)
    expect(v).toBeCloseTo(6 + (10 - 15) / 30, 5);
  });

  it("does not age an infant down by a month (the p50→p94 regression)", () => {
    // Born 20 Mar, weighed 10 May: 51 days ≈ 1.68 months. The double-subtraction reported
    // 0.667, which against the steep WHO 0-2mo anchors read a p50 baby as ~94th percentile.
    expect(monthsBetween("2024-03-20", "2024-05-10")).toBeCloseTo(1.6667, 3);
    // And a measurement inside the first month is no longer clamped to 0.
    expect(monthsBetween("2020-01-15", "2020-02-10")).toBeCloseTo(0.8333, 3);
  });

  it("adds a positive fractional part when target day-of-month is later", () => {
    const v = monthsBetween("2020-01-15", "2020-04-20");
    // 3 months, date 20 >= 15 no decrement, + (20-15)/30
    expect(v).toBeCloseTo(3 + (20 - 15) / 30, 5);
  });

  it("clamps negatives to 0 (target before birth)", () => {
    expect(monthsBetween("2020-06-01", "2020-01-01")).toBe(0);
  });
});

describe("bandAt", () => {
  const bands: Band[] = [
    { m: 0, p3: 2, p50: 4, p97: 6 },
    { m: 10, p3: 4, p50: 8, p97: 12 },
    { m: 20, p3: 6, p50: 12, p97: 18 },
  ];

  it("clamps below the first sample to the first band", () => {
    expect(bandAt(bands, -5)).toEqual(bands[0]);
    expect(bandAt(bands, 0)).toEqual(bands[0]);
  });

  it("clamps above the last sample to the last band", () => {
    expect(bandAt(bands, 999)).toEqual(bands[2]);
    expect(bandAt(bands, 20)).toEqual(bands[2]);
  });

  it("interpolates linearly at the midpoint", () => {
    const b = bandAt(bands, 5); // halfway between m=0 and m=10
    expect(b.m).toBe(5);
    expect(b.p3).toBeCloseTo(3, 5);
    expect(b.p50).toBeCloseTo(6, 5);
    expect(b.p97).toBeCloseTo(9, 5);
  });

  it("returns exact endpoint values when months equals a sample point", () => {
    const b = bandAt(bands, 10);
    expect(b.p3).toBeCloseTo(4, 5);
    expect(b.p50).toBeCloseTo(8, 5);
    expect(b.p97).toBeCloseTo(12, 5);
  });
});

describe("estimatePercentile", () => {
  it("returns null when age is below the chart range", () => {
    expect(estimatePercentile(bmiChart, "male", 12, 16)).toBeNull();
  });

  it("returns null when age is above the chart range", () => {
    expect(estimatePercentile(weightChart, "male", 61, 10)).toBeNull();
  });

  it("returns ~50 for a value on the P50 line", () => {
    const b = bandAt(weightChart.bands.male, 12);
    const p = estimatePercentile(weightChart, "male", 12, b.p50);
    expect(p).toBe(50);
  });

  it("returns ~3 for a value on the P3 line", () => {
    const b = bandAt(weightChart.bands.male, 12);
    // value < p50 branch (value == p3 boundary is not <= p3-strict? p3 <= p3 true)
    const p = estimatePercentile(weightChart, "male", 12, b.p3);
    // value <= p3 -> round(value/p3 * 3) = round(3) = 3
    expect(p).toBe(3);
  });

  it("returns ~97 for a value on the P97 line", () => {
    const b = bandAt(weightChart.bands.male, 12);
    const p = estimatePercentile(weightChart, "male", 12, b.p97);
    // value >= p97 -> 97 + round((0)/p97*3) = 97
    expect(p).toBe(97);
  });

  it("floors very small values at 1 (below P3 branch)", () => {
    const p = estimatePercentile(weightChart, "male", 12, 0.001);
    expect(p).toBe(1);
  });

  it("caps very large values at 99 (above P97 branch)", () => {
    const b = bandAt(weightChart.bands.male, 12);
    const p = estimatePercentile(weightChart, "male", 12, b.p97 * 100);
    expect(p).toBe(99);
  });

  it("interpolates between P3 and P50 for a mid-low value", () => {
    const b = bandAt(weightChart.bands.male, 12);
    const mid = (b.p3 + b.p50) / 2;
    const p = estimatePercentile(weightChart, "male", 12, mid) as number;
    expect(p).toBeGreaterThan(3);
    expect(p).toBeLessThan(50);
    // Halfway between P3 and P50 lands ~26-27 (subject to float rounding).
    expect(p).toBeGreaterThanOrEqual(26);
    expect(p).toBeLessThanOrEqual(27);
  });

  it("interpolates between P50 and P97 for a mid-high value", () => {
    const b = bandAt(weightChart.bands.male, 12);
    const mid = (b.p50 + b.p97) / 2;
    const p = estimatePercentile(weightChart, "male", 12, mid) as number;
    expect(p).toBeGreaterThan(50);
    expect(p).toBeLessThan(97);
    // Halfway between P50 and P97 lands ~73-74 (subject to float rounding).
    expect(p).toBeGreaterThanOrEqual(73);
    expect(p).toBeLessThanOrEqual(74);
  });

  it("is monotonic in value within the band", () => {
    const b = bandAt(weightChart.bands.female, 24);
    const low = estimatePercentile(weightChart, "female", 24, b.p3 + 0.1) as number;
    const high = estimatePercentile(weightChart, "female", 24, b.p97 - 0.1) as number;
    expect(low).toBeLessThan(high);
  });
});

describe("percentileLabel", () => {
  it("renders an em dash for null", () => {
    expect(percentileLabel(null)).toBe("—");
  });

  it("uses 'st' for 1, 21, 31 but 'th' for 11", () => {
    expect(percentileLabel(1)).toBe("1st percentile");
    expect(percentileLabel(21)).toBe("21st percentile");
    expect(percentileLabel(11)).toBe("11th percentile");
  });

  it("uses 'nd' for 2, 22 but 'th' for 12", () => {
    expect(percentileLabel(2)).toBe("2nd percentile");
    expect(percentileLabel(22)).toBe("22nd percentile");
    expect(percentileLabel(12)).toBe("12th percentile");
  });

  it("uses 'rd' for 3, 23 but 'th' for 13", () => {
    expect(percentileLabel(3)).toBe("3rd percentile");
    expect(percentileLabel(23)).toBe("23rd percentile");
    expect(percentileLabel(13)).toBe("13th percentile");
  });

  it("uses 'th' for the common cases", () => {
    expect(percentileLabel(50)).toBe("50th percentile");
    expect(percentileLabel(97)).toBe("97th percentile");
    expect(percentileLabel(4)).toBe("4th percentile");
  });
});
