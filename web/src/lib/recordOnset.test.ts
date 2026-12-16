import { describe, expect, it } from "vitest";
import {
  ONSET_COPY,
  onsetAgeLabel,
  onsetFormError,
  showsOnsetField,
  parseOnsetAge,
  stripReservedOnsetKeys,
} from "@/lib/recordOnset";

// Typed age at onset. Twins: Android `ui/RecordOnset.kt` ↔ iOS `UI/RecordOnset.swift`.
describe("onsetAgeLabel", () => {
  it.each([
    [{ onset_age_years: 42, onset_age_precision: "years" }, "Onset at age 42"],
    [{ onset_age_years: 42, onset_age_precision: "approximate" }, "Onset around age 42"],
    [{ onset_age_years: null, onset_age_precision: "unknown" }, "Onset age unknown"],
    [{}, "Onset age unknown"],
    [{ onset_age_years: 0, onset_age_precision: "years" }, "Onset at age 0"],
    [{ onset_age_years: 130, onset_age_precision: "approximate" }, "Onset around age 130"],
    [{ onset_age_years: 131, onset_age_precision: "years" }, "Onset age unknown"],
    [{ onset_age_years: -1, onset_age_precision: "years" }, "Onset age unknown"],
    [{ onset_age_years: 4.5, onset_age_precision: "years" }, "Onset age unknown"],
    [{ onset_age_years: 42, onset_age_precision: "unknown" }, "Onset age unknown"],
    [{ onset_age_years: 42 }, "Onset age unknown"],
    [{ onset_age_years: 42, onset_age_precision: "months" }, "Onset age unknown"],
  ] as const)("renders completed years honestly (%j)", (value, label) => {
    expect(onsetAgeLabel(value)).toBe(label);
  });
});

describe("parseOnsetAge", () => {
  it.each([
    ["0", 0], ["42", 42], ["130", 130],
    ["", null], [" 42", null], ["42 ", null], ["131", null], ["-1", null], ["4.5", null],
    ["1e2", null], ["٤٢", null], ["0042", null], ["042", 42],
  ] as const)("%j → %j", (text, expected) => {
    expect(parseOnsetAge(text)).toBe(expected);
  });
});

describe("onsetFormError", () => {
  it("needs a whole age from 0 to 130 unless the age is unknown", () => {
    expect(onsetFormError("unknown", "")).toBeNull();
    expect(onsetFormError("unknown", "garbage")).toBeNull();
    expect(onsetFormError("years", "42")).toBeNull();
    expect(onsetFormError("approximate", "")).toBe(ONSET_COPY.invalid);
    expect(onsetFormError("years", "200")).toBe(ONSET_COPY.invalid);
    expect(ONSET_COPY.invalid).toBe("Enter an age from 0 to 130, or choose unknown.");
  });
});

describe("stripReservedOnsetKeys", () => {
  it("drops only the two reserved keys", () => {
    expect(
      stripReservedOnsetKeys({ onset_age_years: "42", onset_age_precision: "years", dose: "5" }),
    ).toEqual({ dose: "5" });
    expect(stripReservedOnsetKeys(null)).toEqual({});
  });
});

it("pins the form copy", () => {
  expect(ONSET_COPY).toMatchObject({
    field: "Age at onset",
    exact: "Exact age",
    approximate: "Approximate age",
    unknown: "I don't know",
    ageField: "Age in years",
    hereditary: "Relevant to blood relatives",
    hereditaryHint:
      "This can help blood relatives understand their family history. Keep private still controls whether it can be shared.",
  });
});

describe("showsOnsetField", () => {
  it("offers the age for conditions and family history, and for any record holding one", () => {
    expect(showsOnsetField("condition")).toBe(true);
    expect(showsOnsetField("family_history")).toBe(true);
    expect(showsOnsetField("note")).toBe(false);
    expect(showsOnsetField("note", { onset_age_years: 3, onset_age_precision: "years" })).toBe(true);
    expect(showsOnsetField("note", { onset_age_years: null, onset_age_precision: "unknown" })).toBe(false);
  });
});
