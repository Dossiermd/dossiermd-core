import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/lab_reference_ranges_v1.json";
import {
  autoFlag,
  canonicalUnit,
  labTrendPointRanges,
  labTrendRanges,
  labTrendSeries,
  computeQualitativeFlag,
  convertLabValue,
  humanizeAnalyte,
  COLLECTION_DATE_NEEDED,
  LAB_DIALOG_INTRO,
  LAB_DISCLAIMER,
  normaliseLabUnit,
  formatLabValue,
  onboardingRangeNote,
  PER_POINT_RANGES_SPOKEN,
  RANGE_CAVEAT,
  RANGES_DIFFER_NOTE,
  REFERENCE_BAND_LABEL,
  referenceText,
  refSourceSuffix,
  REPORT_FLAG_LABEL,
  REPORT_FLAG_NOT_MARKED,
  RANGE_UNREAD_NOTE,
  REPORT_FLAG_OPTIONS,
  resultValue,
  rowFlag,
  seedRange,
  suggestedRangeIn,
  seedRefSource,
  SOME_SUGGESTED_NOTE,
  SUGGESTED_BAND_LABEL,
  SUGGESTED_SUFFIX,
  unitNote,
  type LabPointRange,
  type RefSource,
} from "./labs";
import type { ResultFlag } from "./types";

// Twin of the backend suite in `tests/test_labs.py`.
// If a number here moves without the Python side moving, the twin has drifted.

describe("flag derivation", () => {
  it("never flags a qualitative result normal just because it has no number", () => {
    // The bug: `value_text` with no `value` fell through to `normal`, so a REACTIVE hepatitis
    // serology rendered a green "Normal" badge and was hidden by the "Abnormal only" filter.
    expect(computeQualitativeFlag("REACTIVE", "Non-reactive")).toBe("abnormal");
    expect(computeQualitativeFlag("Negative", "Negative")).toBe("normal");
    expect(computeQualitativeFlag("Not detected", "Negative")).toBe("normal");
  });

  it("declines to judge a numeric or unrecognised qualitative reference", () => {
    // A false `normal` must never happen, but a false `abnormal` erodes trust — so speak only
    // when the reference is a recognisable negative-expectation and neither side is numeric.
    expect(computeQualitativeFlag("0.3", "<0.5")).toBe("indeterminate");
    expect(computeQualitativeFlag("Group A", "Group B")).toBe("indeterminate");
    expect(computeQualitativeFlag("Positive", null)).toBe("indeterminate");
    expect(computeQualitativeFlag(null, "Negative")).toBe("indeterminate");
  });

  it("falls back to indeterminate with no range at all", () => {
    expect(autoFlag(5, null, null)).toBe("indeterminate");
    expect(autoFlag(null, 1, 2)).toBe("indeterminate");
  });

  it("previews a qualitative row the same way the server will store it", () => {
    // The preview is the ONLY client-side flag computation. A stored flag is never re-derived
    // on a client — the server resolves it (the result's own range + the report's flag) and
    // every surface renders that. This pins preview == server for the qualitative path.
    expect(autoFlag(null, null, null, "REACTIVE", "Non-reactive")).toBe("abnormal");
    expect(autoFlag(null, null, null, "Negative", "Negative")).toBe("normal");
  });
});

// TWIN: web/src/lib/labs.test.ts ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift
// ↔ tests/test_lab_reference_ranges.py, all reading tests/fixtures/lab_reference_ranges_v1.json.
describe("reference range sources (shared vectors)", () => {
  it("uses the fixture's copy byte for byte", () => {
    expect(SUGGESTED_SUFFIX).toBe(fixture.copy.suggested_suffix);
    expect(REPORT_FLAG_LABEL).toBe(fixture.copy.report_flag_label);
    expect(REPORT_FLAG_NOT_MARKED).toBe(fixture.copy.report_flag_not_marked);
    expect(RANGE_UNREAD_NOTE).toBe(fixture.copy.range_unread_note);
    expect(RANGE_CAVEAT).toBe(fixture.copy.range_caveat);
    expect(LAB_DIALOG_INTRO).toBe(fixture.copy.lab_dialog_intro);
    expect(COLLECTION_DATE_NEEDED).toBe(fixture.copy.collection_date_needed);
    expect(LAB_DISCLAIMER).toBe(fixture.copy.lab_disclaimer);
    expect([...REPORT_FLAG_OPTIONS]).toEqual(fixture.report_flag_options);
  });

  it.each(fixture.ref_source_suffix)("suffixes a $ref_source range with $expected", ({ ref_source, expected }) => {
    expect(refSourceSuffix(ref_source as RefSource | null)).toBe(expected);
  });

  it("adds no suffix for a result from an archive written before the field existed", () => {
    expect(refSourceSuffix(undefined)).toBe("");
  });

  it.each(fixture.seed_ref_source)("seeds a review row: $name", (v) => {
    expect(seedRefSource(v.printed_low, v.printed_high, v.filled_low, v.filled_high)).toBe(v.expected);
  });

  it.each(fixture.seed_range)("seeds a review range: $name", (v) => {
    expect(seedRange(v.printed_low, v.printed_high, v.catalog_low, v.catalog_high)).toEqual(v.expected);
  });

  it.each(fixture.suggested_range_in)("states a suggestion in a row's unit: $name", (v) => {
    const got = suggestedRangeIn(v.analyte, v.catalog_low, v.catalog_high, v.catalog_unit, v.unit);
    if (v.expected == null) return expect(got).toBeNull();
    expect(got).not.toBeNull();
    for (const side of ["low", "high"] as const) {
      const want = v.expected[side];
      if (want == null) expect(got![side]).toBeNull();
      else expect(Math.abs(got![side]! - want)).toBeLessThan(1e-9);
    }
  });

  it.each(fixture.row_flag)("flags a row: $name", (v) => {
    expect(rowFlag(v.report_flag as ResultFlag | null, v.value, v.ref_low, v.ref_high, v.value_text, v.ref_text))
      .toBe(v.expected);
    // Without a recorded report flag the row's flag IS the range comparison.
    if (v.report_flag == null) {
      expect(autoFlag(v.value, v.ref_low, v.ref_high, v.value_text, v.ref_text)).toBe(v.expected);
    }
  });

  it.each(fixture.onboarding_range_note)("states the onboarding suggestion for $band $unit", ({ band, unit, expected }) => {
    expect(onboardingRangeNote(band, unit)).toBe(expected);
  });
});

// A lab trend never draws one report's range over another report's results.
// TWIN: web/src/lib/labs.test.ts ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift, all reading
// the `trend_ranges` vectors of tests/fixtures/lab_reference_ranges_v1.json.
describe("lab trend ranges (shared vectors)", () => {
  it("uses the fixture's trend copy byte for byte", () => {
    expect(RANGES_DIFFER_NOTE).toBe(fixture.copy.ranges_differ_note);
    expect(PER_POINT_RANGES_SPOKEN).toBe(fixture.copy.per_point_ranges_spoken);
    expect(REFERENCE_BAND_LABEL).toBe(fixture.copy.reference_band_label);
    expect(SUGGESTED_BAND_LABEL).toBe(fixture.copy.suggested_band_label);
    expect(SOME_SUGGESTED_NOTE).toBe(fixture.copy.some_suggested_note);
  });

  it.each(fixture.trend_ranges)("$name", ({ points, expected }) => {
    expect(labTrendRanges(points as LabPointRange[])).toEqual({
      band: expected.band,
      perPoint: expected.per_point,
      differ: expected.differ,
      suggested: expected.suggested,
    });
  });

  const point = (over: Partial<{ collected_on: string; panel_id: string; value: number | null; unit: string | null;
    ref_low: number | null; ref_high: number | null; ref_source: RefSource | null }>) => ({
    collected_on: "2026-01-01", panel_id: "p", value: 1, unit: null, ref_low: null, ref_high: null, ...over,
  });

  it("converts each plotted result's own range into the axis unit", () => {
    // An HbA1c series moving from % (DCCT) to mmol/mol (IFCC) plots on the % axis; the IFCC
    // report's own 20–38 mmol/mol range is converted with it, never left in mmol/mol.
    const plot = labTrendSeries("hba1c", [
      point({ collected_on: "2026-01-01", panel_id: "a", value: 6.2, unit: "%", ref_low: 4.0, ref_high: 5.6, ref_source: "report" }),
      point({ collected_on: "2026-02-01", panel_id: "b", value: 42, unit: "mmol/mol", ref_low: 20, ref_high: 38, ref_source: "suggested" }),
    ]);
    expect(plot.unit).toBe("%");
    const [dcct, ifcc] = labTrendPointRanges("hba1c", plot);
    expect(dcct).toEqual({ low: 4.0, high: 5.6, suggested: false });
    expect(ifcc.low).toBeCloseTo(20 / 10.929 + 2.15, 12);
    expect(ifcc.high).toBeCloseTo(38 / 10.929 + 2.15, 12);
    expect(ifcc.suggested).toBe(true);
    // 3.98–5.63 % is not the % report's 4.0–5.6, so each result keeps its own.
    expect(labTrendRanges([dcct, ifcc]).differ).toBe(true);
  });

  it("returns null bounds it cannot convert, rather than a range in the wrong unit", () => {
    // There is no % → mmol/mol conversion, so a % range on a mmol/mol axis draws nothing.
    const onIfcc = { unit: "mmol/mol", points: [
      { point: point({ unit: "%", ref_low: 4.0, ref_high: 5.6, ref_source: "report" }), value: 42, converted: true },
    ] };
    expect(labTrendPointRanges("hba1c", onIfcc)).toEqual([{ low: null, high: null, suggested: false }]);
    // A unitless axis cannot vouch for a range carrying a unit.
    const unitless = { unit: null, points: [
      { point: point({ unit: "mg/L", ref_low: 1, ref_high: 2, ref_source: "suggested" }), value: 1.5, converted: false },
    ] };
    expect(labTrendPointRanges("custom", unitless)).toEqual([{ low: null, high: null, suggested: true }]);
  });

  it("only calls our own suggestion suggested — an old result without a source is not", () => {
    const plot = labTrendSeries("custom", [
      point({ panel_id: "a", unit: "mg/L", ref_low: 1, ref_high: 2, ref_source: "user" }),
      point({ panel_id: "b", unit: "mg/L", ref_low: 1, ref_high: 2 }),
      point({ panel_id: "c", unit: "mg/L", ref_low: 1, ref_high: 2, ref_source: null }),
      point({ panel_id: "d", unit: "mg/L", ref_low: null, ref_high: 2, ref_source: "suggested" }),
    ]);
    expect(labTrendPointRanges("custom", plot).map((r) => r.suggested)).toEqual([false, false, false, true]);
  });
});

describe("unit conversion", () => {
  it("converts HbA1c between IFCC and DCCT rather than plotting both", () => {
    // 42 mmol/mol IS 6.0 % — plotted raw against 6.2 % on an axis labelled "%" it drew a
    // steep RISE, i.e. an improvement rendered as a sixfold deterioration.
    expect(convertLabValue("hba1c", 42, "mmol/mol", "%")).toBeCloseTo(6.0, 1);
    expect(convertLabValue("hba1c", 6.2, "%", "%")).toBe(6.2);
    expect(canonicalUnit("hba1c", ["%", "mmol/mol"])).toBe("%");
  });

  it("converts lipids and glucose from mg/dL", () => {
    expect(convertLabValue("ldl", 100, "mg/dL", "mmol/L")).toBeCloseTo(2.586, 2);
    expect(convertLabValue("glucose_fasting", 90, "mg/dL", "mmol/L")).toBeCloseTo(4.995, 2);
    expect(convertLabValue("triglycerides", 150, "mg/dL", "mmol/L")).toBeCloseTo(1.694, 2);
  });

  it("EXCLUDES rather than coerces a unit it cannot convert", () => {
    // Silent coercion is exactly how the mixed-unit bug hid; returning null makes the caller
    // drop the point and say so.
    expect(convertLabValue("hba1c", 5, "bananas", "%")).toBeNull();
    expect(convertLabValue("ldl", 3, null, "mmol/L")).toBeNull();
    // An analyte with no conversion table and one agreed unit is left alone.
    expect(canonicalUnit("hep_c_ab", [null, null])).toBeNull();
    expect(canonicalUnit("custom_thing", ["ng/mL", "ng/mL"])).toBe("ng/mL");
    expect(canonicalUnit("custom_thing", ["ng/mL", "µg/L"])).toBeNull();
  });
});

describe("humanizeAnalyte", () => {
  it("never lets a raw slug reach the screen", () => {
    expect(humanizeAnalyte("hep_c_ab")).toBe("Hep c ab");
    expect(humanizeAnalyte("hba1c")).toBe("Hba1c");
  });
});

// LAB_UNIT_VECTORS_V1_BEGIN
const labUnitVectors = JSON.parse(String.raw`
{
  "normalise": [["umol/L","µmol/l"],["µmol/l","µmol/l"],["μmol/L","µmol/l"],[" UMOL / L ","µmol/l"],["\tμmol\u00a0/ L\n","µmol/l"],["ug/L","µg/l"],["uIU/mL","µiu/ml"],["uL","µl"],["U/L","u/l"],["IU/L","iu/l"],["ugly/L","ugly/l"],["mmol/mol","mmol/mol"],["mmol*mol","mmol*mol"],[null,""],["10^3/uL","10^3/µl"],["K/uL","k/µl"],["x10E3/uL","x10e3/µl"],["cells/uL","cells/µl"],["pg/uL","pg/µl"],["ug/uL","µg/µl"],["mU/L","mu/l"],["mg/U","mg/u"],["U/uL","u/µl"],["/ug","/µg"]],
  "factors": [["hba1c",62,"mmol/mol","%",7.8229801445694935],["total_cholesterol",38.67,"mg/dL","mmol/L",1],["ldl",38.67,"mg/dL","mmol/L",1],["hdl",38.67,"mg/dL","mmol/L",1],["triglycerides",88.57,"mg/dL","mmol/L",1],["glucose_fasting",18.016,"mg/dL","mmol/L",1],["glucose_random",18.016,"mg/dL","mmol/L",1],["creatinine",1,"mg/dL","µmol/L",88.4],["bilirubin",1,"mg/dL","µmol/L",17.1],["calcium",4,"mg/dL","mmol/L",1],["hemoglobin",13,"g/dL","g/L",130]]
}
`) as { normalise: [string | null, string][]; factors: [string, number, string, string, number][] };
// LAB_UNIT_VECTORS_V1_END

describe("lab unit golden vectors", () => {
  it.each(["constructor", "__proto__", "toString", "hasOwnProperty"])("treats %s as an opaque analyte and unit", (key) => {
    expect(canonicalUnit(key, [null, null])).toBeNull();
    expect(canonicalUnit(key, ["ng/mL", "ng/mL"])).toBe("ng/mL");
    expect(canonicalUnit(key, ["ng/mL", "µg/L"])).toBeNull();
    expect(convertLabValue(key, 0.004, "mg/dL", "mmol/L")).toBeNull();
    expect(convertLabValue(key, 0.004, "ng/mL", "ng/mL")).toBe(0.004);
    expect(canonicalUnit("custom", [key, key])).toBe(key);
    expect(convertLabValue("hba1c", 0.004, key, "%")).toBeNull();
    expect(convertLabValue("hba1c", 0.004, "%", key)).toBeNull();
    expect(convertLabValue("custom", 0.004, key, key)).toBe(0.004);
  });
  it.each(labUnitVectors.normalise)("normalises %s without changing dimensions", (unit, expected) => {
    expect(normaliseLabUnit(unit)).toBe(expected);
  });
  it.each(labUnitVectors.factors)("retains the reviewed %s factor", (analyte, value, unit, target, expected) => {
    expect(convertLabValue(analyte, value, unit, target)).toBeCloseTo(expected, 9);
  });
  it("includes micro aliases and keeps enzyme units and dimensions distinct", () => {
    for (const unit of ["umol/L", "µmol/l", "μmol/L", " UMOL / L ", "\tμmol\u00a0/ L\n"]) {
      expect(convertLabValue("creatinine", 78, unit, " µMOL / L ")).toBe(78);
    }
    expect(convertLabValue("creatinine", 78, "U/L", "µmol/L")).toBeNull();
    expect(convertLabValue("custom", 1, "IU/L", "µIU/L")).toBeNull();
    expect(convertLabValue("custom", 1, "µg/L", "µg/mL")).toBeNull();
    expect(canonicalUnit("custom", ["ug/L", " μg / L "])).toBe("ug/L");
    expect(normaliseLabUnit("ug^2")).toBe("µg^2");
    expect(normaliseLabUnit("uL·L")).toBe("µl·l");
    expect(normaliseLabUnit("umolar/L")).toBe("umolar/l");
  });
  it.each(["10^3/uL", "K/uL", "x10E3/uL", "cells/uL", "pg/uL", "ug/uL"])("includes component aliases for %s", (unit) => {
    const target = unit.replaceAll("u", "µ");
    expect(canonicalUnit("platelets", [unit, target])).toBe(unit);
    expect(convertLabValue("platelets", 123, unit, target)).toBe(123);
    expect(convertLabValue("platelets", 123, target, unit)).toBe(123);
  });
});

// TWIN: web/src/lib/labs.test.ts ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
// LAB_TREND_VECTORS_V1_BEGIN
const labTrendVectors = JSON.parse(String.raw`
{
  "series": [
    ["custom",[[1,"mg/L"],[2,"ug/L"]],"ug/L",[2],0,1,"1 result in another unit is not shown."],
    ["custom",[[1," MG/L"],[2,"mg/l"]],"mg/l",[1,2],0,0,null],
    ["custom",[[1,null],[2,null]],null,[1,2],0,0,null],
    ["custom",[[1,"mg/L"],[2,null]],null,[2],0,1,"1 result in another unit is not shown."],
    ["custom",[[1,null],[2,"mg/L"]],"mg/L",[2],0,1,"1 result in another unit is not shown."],
    ["custom",[[1,"mg/L"],[2,"ug/L"],[3,"mg/L"]],"mg/L",[1,3],0,1,"1 result in another unit is not shown."],
    ["custom",[[1,"ug/L"],[2," μg / L "]]," μg / L ",[1,2],0,0,null],
    ["hba1c",[[62,"mmol/mol"],[7,"%"]],"%",[7.8229801445694935,7],1,0,"1 result converted to %."],
    ["custom",[[1,null],[2,""],[3,"  "]],null,[1,2,3],0,0,null],
    ["hba1c",[[1,null],[2,null]],"%",[],0,2,"2 results in another unit are not shown."],
    ["custom",[],null,[],0,0,null],
    ["custom",[[1,"mg/L","2026-10-16","f0000000-0000-4000-8000-000000000001"],[2,"ug/L","2026-10-16","90000000-0000-4000-8000-000000000002"]],"mg/L",[1],0,1,"1 result in another unit is not shown."]
  ]
}
`) as { series: [string, [number, string | null, string?, string?][], string | null, number[], number, number, string | null][] };
// LAB_TREND_VECTORS_V1_END

describe("lab trend single-unit golden vectors", () => {
  it.each(labTrendVectors.series)("plots %s %j on one axis", (analyte, rows, unit, values, converted, excluded, note) => {
    const source = rows.map(([value, unit, collected_on, panel_id], i) => ({
      value, unit, collected_on: collected_on ?? `2026-10-${10 + i}`, panel_id: panel_id ?? `p${i}`,
    }));
    for (const input of [source, [...source].reverse()]) {
      const before = structuredClone(input);
      const plot = labTrendSeries(analyte, input);
      expect(plot.unit).toBe(unit);
      expect(plot.points.map((p) => p.value)).toEqual(values);
      expect(plot.converted).toBe(converted);
      expect(plot.excluded).toBe(excluded);
      expect(unitNote(plot.converted, plot.excluded, plot.unit)).toBe(note);
      expect(input).toEqual(before);
    }
  });

  it("uses analyte position to break ties within one panel", () => {
    const source = [2, 1].map((value) => ({
      panel_id: "f0000000-0000-4000-8000-000000000001", collected_on: "2026-10-16",
      value, unit: "mg/L",
    }));
    const before = structuredClone(source);
    expect(labTrendSeries("custom", source).points.map((p) => p.value)).toEqual([2, 1]);
    expect(source).toEqual(before);
  });
});

// TWIN: Python tests/test_lab_units.py (payload drift only) ↔ web/src/lib/labs.test.ts
// ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
// LAB_DISPLAY_VECTORS_V1_BEGIN
const labDisplayVectors = JSON.parse(String.raw`
{
  "numeric": [
    ["hba1c",7.8229801445694935,"%","en-GB","7.8"],
    ["hba1c",7,"%","en-GB","7.0"],
    ["hba1c",62.5,"mmol/mol","en-GB","63"],
    ["hba1c",-62.5,"mmol/mol","en-GB","-63"],
    ["hba1c",7.85,"%","en-GB","7.9"],
    ["hba1c",-7.85,"%","en-GB","-7.9"],
    ["ldl",0.005,"mmol/L","en-GB","0.01"],
    ["ldl",-0.005,"mmol/L","en-GB","-0.01"],
    ["ldl",1.005,"mmol/L","en-GB","1.01"],
    ["ldl",-1.005,"mmol/L","en-GB","-1.01"],
    ["creatinine",0.845,"mg/dL","en-GB","0.85"],
    ["psa",0.004,"ng/mL","en-GB","0.004"],
    ["tsh",0.005,"mIU/L","en-GB","0.005"],
    ["troponin_i",0.012,"ng/mL","en-GB","0.012"],
    ["custom",0.30000000000000004,"mg/L","en-GB","0.3"],
    ["custom",1.005,"mg/L","en-GB","1.005"],
    ["custom",1.2,"mg/L","en-GB","1.2"],
    ["custom",-0.0,"mg/L","en-GB","0"],
    ["ldl",0,"mmol/L","en-GB","0"],
    ["ldl",-0.004,"mmol/L","en-GB","0"],
    ["hba1c",0,"%","en-GB","0.0"],
    ["custom",null,null,"en-GB","—"],
    ["hba1c",7.8229801445694935,"%","de-DE","7,8"],
    ["ldl",1234.567,"mmol/L","de-DE","1234,57"],
    ["ldl",1.005,"mmol/L","invalid_locale","1.01"],
    ["ldl",1.005,"mmol/L","de-a","1.01"],
    ["hba1c",7.85," % ","en-GB","7.9"],
    ["creatinine",0.845," μMOL / L ","en-GB","0.85"],
    ["hba1c",0.004,"ng/mL","en-GB","0.004"],
    ["ldl",1.005,"mg/L","en-GB","1.005"],
    ["custom",1e-10,"mg/L","en-GB","0.0000000001"],
    ["custom",1.23456789014,"mg/L","en-GB","1.2345678901"],
    ["custom",-1.23456789015,"mg/L","en-GB","-1.2345678902"],
    ["constructor",0.004,null,"en-GB","0.004"],
    ["constructor",0.004,"ng/mL","en-GB","0.004"],
    ["constructor",0.004,"constructor","en-GB","0.004"],
    ["hba1c",0.004,"constructor","en-GB","0.004"],
    ["ldl",0.004,"constructor","en-GB","0.004"],
    ["__proto__",0.004,null,"en-GB","0.004"],
    ["__proto__",0.004,"ng/mL","en-GB","0.004"],
    ["__proto__",0.004,"__proto__","en-GB","0.004"],
    ["hba1c",0.004,"__proto__","en-GB","0.004"],
    ["ldl",0.004,"__proto__","en-GB","0.004"],
    ["toString",0.004,null,"en-GB","0.004"],
    ["toString",0.004,"ng/mL","en-GB","0.004"],
    ["toString",0.004,"toString","en-GB","0.004"],
    ["hba1c",0.004,"toString","en-GB","0.004"],
    ["ldl",0.004,"toString","en-GB","0.004"],
    ["hasOwnProperty",0.004,null,"en-GB","0.004"],
    ["hasOwnProperty",0.004,"ng/mL","en-GB","0.004"],
    ["hasOwnProperty",0.004,"hasOwnProperty","en-GB","0.004"],
    ["hba1c",0.004,"hasOwnProperty","en-GB","0.004"],
    ["ldl",0.004,"hasOwnProperty","en-GB","0.004"]
  ]
}
`) as { numeric: [string, number | null, string | null, string, string][] };
// LAB_DISPLAY_VECTORS_V1_END

describe("lab display formatter", () => {
  it.each(labDisplayVectors.numeric)("formats %s %s %s in %s as %s", (analyte, value, unit, locale, expected) => {
    expect(formatLabValue(analyte, value, unit, locale)).toBe(expected);
  });
  it("formats only at display, with decimal ties and original text", () => {
    const converted = convertLabValue("hba1c", 62, "mmol/mol", "%")!;
    expect(converted).toBeCloseTo(62 / 10.929 + 2.15, 12);
    expect(formatLabValue("hba1c", converted, "%", "en-GB")).toBe("7.8");
    expect(converted).not.toBe(7.8);
    expect(formatLabValue("custom", 0.1 + 0.2, "mg/L", "en-GB")).toBe("0.3");
    expect(formatLabValue("hep_c_ab", "  REACTIVE <0.5  ", null, "en-GB")).toBe("  REACTIVE <0.5  ");
    expect(formatLabValue("custom", undefined, null, "en-GB")).toBe("—");
    for (const value of [NaN, Infinity, -Infinity]) {
      expect(formatLabValue("hba1c", value, "%", "en-GB")).toBe("—");
    }
    expect(converted).toBe(62 / 10.929 + 2.15);
  });
  it("uses the row's analyte and unit for results and reference endpoints", () => {
    expect(referenceText({ analyte: "hba1c", unit: "%", ref_low: 4.05,
      ref_high: 6.45, ref_text: null }, "en-GB")).toBe("4.1–6.5");
    const row = { analyte: "psa", unit: "ng/mL", value: 0.004, value_text: null,
      ref_low: 0.005, ref_high: 0.012, ref_text: null };
    expect(resultValue(row, "en-GB")).toBe("0.004 ng/mL");
    expect(referenceText(row, "en-GB")).toBe("0.005–0.012");
    expect(referenceText({ ...row, ref_low: null }, "de-DE")).toBe("≤ 0,012");
    expect(referenceText({ ...row, ref_high: null }, "en-GB")).toBe("≥ 0.005");
    expect(referenceText({ ...row, ref_low: null, ref_high: null }, "en-GB")).toBe("—");
    expect(referenceText({ ...row, ref_low: null, ref_high: null, ref_text: "" }, "en-GB")).toBe("—");
    expect(referenceText({ ...row, ref_text: "  Non-reactive <0.5  " }, "en-GB")).toBe("  Non-reactive <0.5  ");
    expect(resultValue({ ...row, value: null, value_text: "  REACTIVE <0.5  ", unit: null }, "en-GB")).toBe("  REACTIVE <0.5  ");
    expect(resultValue({ ...row, value: 0 }, "en-GB")).toBe("0 ng/mL");
  });
  it("states conversions and exclusions with the native twins' copy", () => {
    expect(unitNote(0, 0, "%")).toBeNull();
    expect(unitNote(2, 0, "%")).toBe("2 results converted to %.");
    expect(unitNote(0, 1, "%")).toBe("1 result in another unit is not shown.");
    expect(unitNote(1, 3, "%")).toBe("1 result converted to % · 3 results in another unit are not shown.");
  });
});


it("does not round a persisted numeric row while displaying it", () => {
  const row = { analyte: "hba1c", value: 62 / 10.929 + 2.15, value_text: null,
    unit: "%", flag: "critical_low" as const, ref_low: 4.05, ref_high: 6.45, ref_text: null };
  const before = JSON.stringify(row);
  expect(resultValue(row, "en-GB")).toBe("7.8 %");
  expect(referenceText(row, "en-GB")).toBe("4.1–6.5");
  expect(JSON.stringify(row)).toBe(before);
});
