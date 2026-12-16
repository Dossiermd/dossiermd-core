import { describe, expect, it } from "vitest";

import {
  medianOf,
  ordinal,
  percentileDefsFor,
  percentileFor,
} from "./percentiles";

describe("percentileFor", () => {
  const hr = percentileDefsFor("heart_rate")[0];

  it("maps the p50 anchor to the 50th percentile", () => {
    // Male 40-59 resting HR p50 = 69.
    expect(percentileFor(hr, "male", 50, 69)).toBe(50);
  });

  it("interpolates linearly between anchors", () => {
    // Male 40-59: p50=69, p75=77. Halfway (73) → 62.5 → rounds to 63.
    expect(percentileFor(hr, "male", 50, 73)).toBe(63);
  });

  it("clamps STRICTLY below p5 and above p95 to the tails", () => {
    expect(percentileFor(hr, "male", 50, 20)).toBe(1);
    expect(percentileFor(hr, "male", 50, 200)).toBe(99);
  });

  it("reports a value exactly on the p5/p95 anchor as the 5th/95th, not the tail", () => {
    // Male 40-59 p5 = 53, p95 = 89.
    expect(percentileFor(hr, "male", 50, 53)).toBe(5);
    expect(percentileFor(hr, "male", 50, 89)).toBe(95);
  });

  it("returns null without a sex or age", () => {
    expect(percentileFor(hr, null, 50, 69)).toBeNull();
    expect(percentileFor(hr, "male", null, 69)).toBeNull();
  });

  it("returns null when age falls outside every band (impossible here — bands cover 18+)", () => {
    expect(percentileFor(hr, "male", 5, 69)).toBeNull();
  });

  it("picks the right band by age", () => {
    // 18-39 female p50 = 72, 60+ female p50 = 70 — a 70 reads differently by age.
    expect(percentileFor(hr, "female", 25, 72)).toBe(50);
    expect(percentileFor(hr, "female", 70, 70)).toBe(50);
  });
});

describe("blood pressure has two components", () => {
  it("exposes systolic (value) and diastolic (value2)", () => {
    const defs = percentileDefsFor("blood_pressure");
    expect(defs.map((d) => d.component)).toEqual(["value", "value2"]);
  });
});

describe("medianOf", () => {
  it("handles odd and even lengths", () => {
    expect(medianOf([3, 1, 2])).toBe(2);
    expect(medianOf([1, 2, 3, 4])).toBe(2.5);
  });
  it("returns null when empty", () => {
    expect(medianOf([])).toBeNull();
  });
});

describe("ordinal", () => {
  it("formats percentile ordinals", () => {
    expect(ordinal(1)).toBe("1st");
    expect(ordinal(2)).toBe("2nd");
    expect(ordinal(3)).toBe("3rd");
    expect(ordinal(11)).toBe("11th");
    expect(ordinal(22)).toBe("22nd");
    expect(ordinal(70)).toBe("70th");
  });
});
