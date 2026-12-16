import { describe, expect, it } from "vitest";
import { bandThresholdsIn } from "./glucoseSummary";

describe("glucose band cut-points", () => {
  it("uses literal per-unit consensus thresholds after checked normalisation", () => {
    expect(bandThresholdsIn("mmol/L")).toEqual([3, 3.9, 10, 13.9]);
    expect(bandThresholdsIn("mg/dL")).toEqual([54, 70, 180, 250]);
    expect(bandThresholdsIn("mg / dl")).toEqual([54, 70, 180, 250]);
    expect(bandThresholdsIn("cups")).toBeNull();
  });
});
