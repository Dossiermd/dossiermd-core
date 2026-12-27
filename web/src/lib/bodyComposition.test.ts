import { describe, expect, it } from "vitest";
import { briCategory, bmiCategory, whrCategory, whtrCategory } from "./analytics";
import { computeBmi, computeBri, computeWhr, computeWhtr } from "./schedule";

describe("body-composition indices", () => {
  it("computes BMI (kg / m²)", () => {
    expect(computeBmi(70, 175)).toBe(22.9);
    expect(computeBmi(0, 175)).toBeNull();
  });

  it("computes waist-to-height ratio", () => {
    expect(computeWhtr(80, 175)).toBe(0.46);
    expect(computeWhtr(90, 180)).toBe(0.5);
    expect(computeWhtr(0, 175)).toBeNull();
  });

  it("computes waist-to-hip ratio", () => {
    expect(computeWhr(90, 100)).toBe(0.9);
    expect(computeWhr(85, 100)).toBe(0.85);
    expect(computeWhr(90, 0)).toBeNull();
  });

  it("computes Body Roundness Index and guards impossible geometry", () => {
    const bri = computeBri(80, 175);
    expect(bri).not.toBeNull();
    expect(bri).toBeCloseTo(2.6, 1);
    // Waist far larger than height → the sqrt argument goes negative; guard returns null.
    expect(computeBri(400, 100)).toBeNull();
  });
});

describe("body-composition category bands", () => {
  it("classifies BMI", () => {
    expect(bmiCategory(17)?.label).toBe("Underweight");
    expect(bmiCategory(22)?.label).toBe("Healthy weight");
    expect(bmiCategory(27)?.label).toBe("Overweight");
    expect(bmiCategory(33)?.label).toBe("Obese");
  });

  it("classifies waist-to-height (healthy < 0.5)", () => {
    expect(whtrCategory(0.46)?.label).toBe("Healthy");
    expect(whtrCategory(0.55)?.label).toBe("Increased risk");
    expect(whtrCategory(0.65)?.label).toBe("High risk");
  });

  it("classifies waist-to-hip with sex-specific cutoffs", () => {
    // Men: cutoff 0.90; women: cutoff 0.85.
    expect(whrCategory(0.88, "male")?.label).toBe("Healthy");
    expect(whrCategory(0.88, "female")?.label).toBe("Abdominal obesity");
    expect(whrCategory(0.84, "female")?.label).toBe("Healthy");
    expect(whrCategory(1.05, "male")?.label).toBe("High risk");
  });

  it("classifies Body Roundness Index", () => {
    expect(briCategory(2.6)?.label).toBe("Very lean");
    expect(briCategory(4)?.label).toBe("Healthy");
    expect(briCategory(6)?.label).toBe("Elevated");
    expect(briCategory(9)?.label).toBe("High");
  });
});
