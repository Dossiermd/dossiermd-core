import { describe, expect, it } from "vitest";
import { resolvedBand } from "@/test/measurementSummaryFixtures";
import type { MetricRange } from "@/lib/types";
import fixture from "../../../tests/fixtures/lab_reference_ranges_v1.json";
import { hasPersonalBounds, offersRangeChoice, RangeCopy, rangeVerdictLabel, shouldPrefillFromSuggestion, suggestedUpsert, suggestionBandText, suggestionNote, suggestionSource, weightTargetRange } from "./ranges";

// TWIN: Android `ui/Ranges.kt` / iOS `UI/Metrics.swift` (`RangeCopy`) pin these same literals.
describe("RangeCopy", () => {
  it("is byte-identical with the shared table", () => {
    expect(RangeCopy).toEqual({
      CHOOSE_RANGE: "Choose a range",
      USE_SUGGESTED: "Use suggested range",
      REMOVE_RANGE: "Remove my range",
      SOURCE_GENERAL: "General adult reference",
      SOURCE_CONDITION: "Based on a condition in this person's record",
      FIELD_BLANK_NOTE: "Leave a field blank for no limit on that side.",
      WITHIN: "Within your range",
      ABOVE: "Above your range",
      BELOW: "Below your range",
      REMOVE_CONFIRM_TITLE: "Remove your range?",
      REMOVE_CONFIRM_BODY: "Readings will no longer be compared with a range until you choose one again.",
      KEEP_RANGE: "Keep it",
      NO_RANGE_YET: "No range set yet",
    });
    expect(RangeCopy.NO_RANGE_YET).toBe(fixture.copy.no_range_yet);
  });

  it("builds the suggestion note", () => {
    expect(suggestionNote("90–120/60–80", "mmHg", RangeCopy.SOURCE_GENERAL)).toBe(
      "Suggested: 90–120/60–80 mmHg — General adult reference. This is general information, not medical advice. Use the range your clinician gave you if you have one.",
    );
    expect(suggestionNote("3.9–7.8", null, "x")).toBe(
      "Suggested: 3.9–7.8 — x. This is general information, not medical advice. Use the range your clinician gave you if you have one.",
    );
  });

  it("formats the suggested band, one-sided too (null only when no edge is available)", () => {
    expect(suggestionBandText({ low: 90, high: 120, value2Low: 60, value2High: 80 })).toBe("90–120/60–80");
    expect(suggestionBandText({ low: 3.9, high: 7.8 })).toBe("3.9–7.8");
    expect(suggestionBandText({ low: 3.9 })).toBe("≥ 3.9");
    expect(suggestionBandText({ high: 10 })).toBe("≤ 10");
    expect(suggestionBandText({ value2Low: 60, value2High: 80 })).toBe("—/60–80");
    expect(suggestionBandText({ low: 90, value2High: 80 })).toBe("≥ 90/≤ 80");
    expect(suggestionBandText({})).toBeNull();
    expect(suggestionBandText(null)).toBeNull();
  });

  it("names the source from the suggestion's label", () => {
    expect(suggestionSource("Condition-based target")).toBe(RangeCopy.SOURCE_CONDITION);
    expect(suggestionSource("General reference")).toBe(RangeCopy.SOURCE_GENERAL);
  });

  it("words a verdict as 'your range', never Normal", () => {
    expect(rangeVerdictLabel("normal")).toBe("Within your range");
    expect(rangeVerdictLabel("high")).toBe("Above your range");
    expect(rangeVerdictLabel("low")).toBe("Below your range");
    for (const v of ["low", "normal", "high"] as const) expect(rangeVerdictLabel(v)).not.toMatch(/normal|band/i);
  });
});

const row = (over: Partial<MetricRange>): MetricRange =>
  ({
    id: "r", member_id: "m", metric_type: "blood_glucose", custom_metric: null, unit: "mmol/L",
    low: null, high: null, target: null, value2_low: null, value2_high: null, favorite: false, ...over,
  }) as MetricRange;

describe("suggestedUpsert / hasPersonalBounds", () => {
  const sug = resolvedBand("mmol/L", { low: 3.9, high: 7.8 });

  it("fills every side the person has not set, in the suggestion's unit", () => {
    expect(suggestedUpsert(sug, undefined, "blood_glucose")).toEqual({
      unit: "mmol/L", low: 3.9, high: 7.8, target: null, value2_low: null, value2_high: null,
    });
  });

  it("keeps what is set (target included) and converts it into the suggestion's unit", () => {
    expect(suggestedUpsert(sug, row({ low: 4.5, target: 5.5 }), "blood_glucose")).toMatchObject({ low: 4.5, high: 7.8, target: 5.5 });
    const mg = suggestedUpsert(sug, row({ low: 90, unit: "mg/dL" }), "blood_glucose")!;
    expect(mg.unit).toBe("mmol/L");
    expect(mg.low).toBeCloseTo(4.995, 2);
    expect(mg.high).toBe(7.8);
  });

  it("offers nothing when there is no suggestion or it fills nothing", () => {
    expect(suggestedUpsert(null, undefined, "blood_glucose")).toBeNull();
    expect(suggestedUpsert(undefined, undefined, "blood_glucose")).toBeNull();
    expect(suggestedUpsert(sug, row({ low: 4, high: 7 }), "blood_glucose")).toBeNull();
    expect(suggestedUpsert(resolvedBand("mmol/L", {}), undefined, "blood_glucose")).toBeNull();
  });

  it("a favourite-only row holds no personal bounds", () => {
    expect(hasPersonalBounds(row({ favorite: true }))).toBe(false);
    expect(hasPersonalBounds(row({ target: 70 }))).toBe(true);
    expect(hasPersonalBounds(undefined)).toBe(false);
  });
});

describe("shouldPrefillFromSuggestion", () => {
  it("fills empty editor fields only while the person has no personal bound", () => {
    expect(shouldPrefillFromSuggestion(undefined)).toBe(true);
    expect(shouldPrefillFromSuggestion(row({ favorite: true }))).toBe(true);
    expect(shouldPrefillFromSuggestion(row({ high: 10 }))).toBe(false);
    expect(shouldPrefillFromSuggestion(row({ target: 70 }))).toBe(false);
    expect(shouldPrefillFromSuggestion(row({ value2_low: 60 }))).toBe(false);
  });
});

// TWIN: shared vectors tests/fixtures/lab_reference_ranges_v1.json `offers_range_choice` ↔ Android
// Ranges.kt / iOS Metrics.swift.
describe("offersRangeChoice", () => {
  it.each(fixture.offers_range_choice)("$name", (row) => {
    expect(offersRangeChoice(row.delivered, row.resolved as never)).toBe(row.expected);
  });
  it("treats an absent resolved range as none", () => {
    expect(offersRangeChoice(true, undefined)).toBe(true);
  });
});

// The same cases: TwinLogicTest.kt and TwinLogicTests.swift.
describe("weightTargetRange", () => {
  it("keeps the person's own low and high in their unit", () => {
    expect(weightTargetRange(undefined, 150, "lb")).toEqual({ unit: "lb", low: null, high: null, target: 150 });
    expect(weightTargetRange({ low: 60, high: null, unit: "kg" }, 70, "kg")).toEqual({ unit: "kg", low: 60, high: null, target: 70 });
    const kept = weightTargetRange({ low: 60, high: 80, unit: "kg" }, 150, "lb")!;
    expect(kept).toMatchObject({ unit: "kg", low: 60, high: 80 });
    expect(kept.target).toBeCloseTo(68.0389, 4);
    expect(weightTargetRange({ low: 60, high: 80, unit: null }, 70, "kg")).toBeNull();
  });
});
