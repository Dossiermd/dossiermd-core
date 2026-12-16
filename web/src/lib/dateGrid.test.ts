import { describe, expect, it } from "vitest";
import { dateGridFallback, dateGridMove } from "./dateGrid";

// G1–G3: Android ui/DateGridTest.kt ↔ iOS DateGridTests.swift.
describe("date-grid civil navigation", () => {
  it.each([
    ["ArrowLeft", "2026-09-08", "2026-09-02"],
    ["ArrowRight", "2026-09-10", "2026-09-16"],
    ["ArrowUp", "2026-09-02", "2026-09-08"],
    ["ArrowDown", "2026-09-16", "2026-09-10"],
    ["Home", "2026-09-07", "2026-09-06"],
    ["End", "2026-09-13", "2026-09-12"],
  ])("G1/G2 %s follows the visual rows", (key, month, heatmap) => {
    expect(dateGridMove("2026-09-09", key, "month", "2026-08-31", "2026-10-11", 1)).toBe(month);
    expect(dateGridMove("2026-09-09", key, "heatmap", "2026-09-01", "2026-09-30", 0)).toBe(heatmap);
  });
  it.each([
    ["2026-01-31", "PageDown", "2026-02-28"],
    ["2024-01-31", "PageDown", "2024-02-29"],
    ["2026-03-31", "PageUp", "2026-02-28"],
    ["2026-12-31", "PageDown", "2027-01-31"],
    ["2026-01-31", "PageUp", "2025-12-31"],
    ["2026-03-28", "ArrowRight", "2026-03-29"],
    ["2026-10-25", "ArrowRight", "2026-10-26"],
  ])("G3 %s %s keeps civil dates and clamps month days", (date, key, expected) => {
    expect(dateGridMove(date, key, "month", "2024-01-01", "2027-12-31", 1)).toBe(expected);
  });
  it("clamps heatmap movement and a retained date after bounds shrink", () => {
    expect(dateGridMove("2026-09-07", "ArrowLeft", "month", "2026-09-07", "2026-09-30", 1)).toBe("2026-09-07");
    expect(dateGridMove("2026-09-09", "PageDown", "heatmap", "2026-09-07", "2026-09-30", 0)).toBe("2026-09-30");
    expect(dateGridFallback("2026-08-20", "2026-09-07", "2026-09-30")).toBe("2026-09-07");
    expect(dateGridFallback("2030-01-01", "2026-09-07", "2026-09-30")).toBe("2026-09-30");
    expect(dateGridFallback("2026-09-09", "2026-09-07", "2026-09-30")).toBe("2026-09-09");
  });
});
