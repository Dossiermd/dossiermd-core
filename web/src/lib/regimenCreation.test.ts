import { describe, expect, it } from "vitest";
import { parseCourseDays, regimenDose } from "./regimenCreation";

// TWIN: Android RegimenCreationTest.kt ↔ iOS RegimenCreationTests.swift — the same literal vectors.
describe("regimenDose", () => {
  it.each([
    ["2,5", " mg ", false, { dose: 2.5, dose_unit: "mg" }],
    ["0.0001", "drops", false, { dose: 0.0001, dose_unit: "drops" }],
    ["", "", true, { dose: null, dose_unit: null }],
    ["", "", false, null],
    ["5", "", false, null],
    ["", "mg", false, null],
    ["0", "mg", false, null],
    ["-1", "mg", false, null],
    ["1e3", "mg", false, null],
    ["NaN", "mg", false, null],
  ] as const)("(%j, %j, %j)", (amount, unit, unknown, expected) => {
    expect(regimenDose(amount, unit, unknown)).toEqual(expected);
  });
});

describe("parseCourseDays", () => {
  it.each([
    ["7", 7], [" 14 ", 14], ["1", 1], ["9999", 9999],
    ["", null], ["0", null], ["-1", null], ["+7", null], ["7.5", null], ["1e1", null],
    ["10000", null], ["٧", null], ["seven", null],
  ] as const)("%j", (raw, expected) => {
    expect(parseCourseDays(raw)).toBe(expected);
  });
});
