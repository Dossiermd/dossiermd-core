import { describe, expect, it } from "vitest";
import { nutritionTrendWindow } from "./nutritionTrendWindow";

describe("Nutrition custom date window", () => {
  it("keeps historical from/to dates inclusive rather than anchoring the span to today", () => {
    expect(nutritionTrendWindow({ preset: "custom", start: "2026-08-20", end: "2026-08-24" }, "2026-09-08"))
      .toEqual({ start: "2026-08-20", end: "2026-08-24" });
  });
  it("normalizes reversed dates and preserves leap/single days", () => {
    expect(nutritionTrendWindow({ preset: "custom", start: "2026-08-24", end: "2026-08-20" }, "2026-09-08"))
      .toEqual({ start: "2026-08-20", end: "2026-08-24" });
    expect(nutritionTrendWindow({ preset: "custom", start: "2024-02-29", end: "2024-02-29" }, "2026-09-08"))
      .toEqual({ start: "2024-02-29", end: "2024-02-29" });
  });
  it("does not silently truncate explicitly selected long intervals", () => {
    expect(nutritionTrendWindow({ preset: "custom", start: "2024-01-01", end: "2026-01-01" }, "2026-09-08"))
      .toEqual({ start: "2024-01-01", end: "2026-01-01" });
  });
  it("preserves preset day counts and invalid-selection fallback", () => {
    expect(nutritionTrendWindow({ preset: "7d" }, "2026-08-30")).toEqual({ start: "2026-08-24", end: "2026-08-30" });
    expect(nutritionTrendWindow({ preset: "14d" }, "2026-08-30")).toEqual({ start: "2026-08-17", end: "2026-08-30" });
    expect(nutritionTrendWindow({ preset: "all" }, "2026-08-30")).toEqual({ start: "2025-08-31", end: "2026-08-30" });
    expect(nutritionTrendWindow({ preset: "custom", start: "invalid" }, "2026-08-30"))
      .toEqual(nutritionTrendWindow({ preset: "all" }, "2026-08-30"));
  });
});
