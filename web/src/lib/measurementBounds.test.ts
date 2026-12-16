import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  altUnitHint,
  bigJump,
  bigJumpNote,
  hasJumpRule,
  indexBounds,
  inputLimits,
  isImplausible,
  isUnusual,
  looksSwapped,
  measurementDraftError,
  measurementValueAllowed,
  rangeBandError,
  rangeFieldError,
  unusualNote,
} from "./measurementBounds";
import type { MetricBounds } from "./types";
import { DECIMAL_HINT } from "./utils";

// ↔ parseNumber.test.ts ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
const PARSE_NUMBER_VECTORS_V1 = String.raw`
[
  ["6,2", 6.2],
  ["6.2", 6.2],
  [" -0,5 ", -0.5],
  [".5", 0.5],
  [",5", 0.5],
  ["5.", 5],
  ["5,", 5],
  ["1,234", 1.234],
  ["+6,2", 6.2],
  ["+.5", 0.5],
  ["-,5", -0.5],
  ["0", 0],
  ["0006,20", 6.2],
  ["\t\n6,2\r ", 6.2],
  ["\u00a06,2\u202f", 6.2],
  ["\ufeff6,2\ufeff", 6.2],
  ["1.234,5", null],
  ["1,234.5", null],
  ["1 000", null],
  ["1\u00a0000", null],
  ["1\u202f000", null],
  ["1'000", null],
  ["6\t2", null],
  ["6\n2", null],
  ["1e3", null],
  ["1E3", null],
  ["1e-3", null],
  ["0x10", null],
  ["0x1p3", null],
  ["1d", null],
  ["1f", null],
  ["inf", null],
  ["nan", null],
  ["0b10", null],
  ["NaN", null],
  ["Infinity", null],
  ["-Infinity", null],
  ["+", null],
  ["-", null],
  [",", null],
  [".", null],
  ["+.", null],
  ["-,", null],
  ["", null],
  ["   ", null],
  ["6,,2", null],
  ["6..2", null],
  ["6,2,", null],
  ["++6", null],
  ["+ 6", null],
  ["6kg", null],
  ["６", null],
  ["٦", null],
  ["−6", null],
  ["6\u200b", null],
  ["9999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999999", null]
]
`;

// The distinction these pin is the whole point: HARD bounds
// reject, SOFT bounds only ask. A real fever and a real hypertensive crisis are outside the
// soft band and must stay loggable — a UI that blocked them would be worse than one that
// accepted -999 kg, because it would refuse the readings that matter most.
const rows: MetricBounds[] = [
  {
    metric_type: "weight",
    unit: "kg",
    hard_min: 0.2,
    hard_max: 650,
    soft_min: 2,
    soft_max: 300,
    value2_hard_min: null,
    value2_hard_max: null,
  },
  {
    metric_type: "temperature",
    unit: "°C",
    hard_min: 20,
    hard_max: 46,
    soft_min: 35,
    soft_max: 40,
    value2_hard_min: null,
    value2_hard_max: null,
  },
] as unknown as MetricBounds[];

const bounds = indexBounds(rows);

describe("isImplausible", () => {
  it("catches the values that started this: negative, zero and absurd weights", () => {
    expect(isImplausible(bounds, "weight", -12, "kg")).toBe(true);
    expect(isImplausible(bounds, "weight", 0, "kg")).toBe(true);
    expect(isImplausible(bounds, "weight", 999999, "kg")).toBe(true);
    expect(isImplausible(bounds, "weight", 76, "kg")).toBe(false);
  });

  it("converts before comparing, so an imperial entry isn't judged against kg", () => {
    expect(isImplausible(bounds, "weight", 168, "lb")).toBe(false); // ≈76 kg
    expect(isImplausible(bounds, "weight", -50, "lb")).toBe(true);
    expect(isImplausible(bounds, "temperature", 98.6, "°F")).toBe(false); // 37 °C
    expect(isImplausible(bounds, "temperature", 900, "°F")).toBe(true);
  });

  it("refuses unsupported units on known metrics", () => {
    expect(isImplausible(bounds, "weight", 5, "zzz")).toBe(true);
  });

  it("has no opinion about a metric with no bounds", () => {
    expect(isImplausible(bounds, "other", 12345, "widgets")).toBe(false);
  });
});

describe("isUnusual", () => {
  it("flags a real fever without calling it impossible", () => {
    expect(isImplausible(bounds, "temperature", 41.5, "°C")).toBe(false);
    expect(isUnusual(bounds, "temperature", 41.5, "°C")).toBe(true);
    expect(isUnusual(bounds, "temperature", 36.8, "°C")).toBe(false);
  });

  it("does not double-report an implausible value as merely unusual", () => {
    expect(isUnusual(bounds, "weight", -12, "kg")).toBe(false);
  });
});

describe("unusualNote", () => {
  it("names the usual range and does not scold", () => {
    const note = unusualNote(bounds, "temperature", 41.5, "°C");
    expect(note).toContain("35");
    expect(note).toContain("40");
    expect(note).toMatch(/Check the value and unit before saving/i);
  });

  it("is null for an ordinary value", () => {
    expect(unusualNote(bounds, "temperature", 36.8, "°C")).toBeNull();
  });
});

describe("inputLimits", () => {
  it("passes the canonical limits straight through in the canonical unit", () => {
    expect(inputLimits(bounds, "weight", "kg")).toEqual({ min: 0.2, max: 650 });
  });

  it("converts the limits into the unit being typed in", () => {
    const { min, max } = inputLimits(bounds, "weight", "lb");
    expect(min).toBeCloseTo(0.2 / 0.45359237, 3);
    expect(max).toBeCloseTo(650 / 0.45359237, 3);
  });

  it("orders the pair after a conversion that inverts them (°C → °F is affine)", () => {
    const { min, max } = inputLimits(bounds, "temperature", "°F");
    expect(min!).toBeLessThan(max!);
  });

  it("leaves the input unbounded rather than wrong for an unconvertible unit", () => {
    expect(inputLimits(bounds, "weight", "zzz")).toEqual({});
  });
});

describe("measurementValueAllowed", () => {
  it("rejects minus input for built-in metrics but keeps custom measurements signed", () => {
    expect(measurementValueAllowed("weight", "-1")).toBe(false);
    expect(measurementValueAllowed("blood_pressure", "−1")).toBe(false);
    expect(measurementValueAllowed("weight", "1.5")).toBe(true);
    expect(measurementValueAllowed("other", "-1")).toBe(true);
  });

  it("uses the strict decimal parser before applying the sign fallback", () => {
    expect(measurementValueAllowed("weight", "1e-3")).toBe(false);
    expect(measurementValueAllowed("weight", "1E-3")).toBe(false);
    expect(measurementValueAllowed("weight", "0.001")).toBe(true);
    expect(measurementValueAllowed("weight", "-1e3")).toBe(false);
  });

  it("keeps the hyphen rule while a value cannot be parsed yet", () => {
    // Mid-typing states. Allowing these would let the field settle on "-" and then swallow every
    // digit typed after it, which is worse than refusing the keystroke.
    expect(measurementValueAllowed("weight", "-")).toBe(false);
    expect(measurementValueAllowed("weight", "1e-")).toBe(false);
    // An empty field must stay clearable through the sign fallback.
    expect(measurementValueAllowed("weight", "")).toBe(true);
    // A unicode minus does not parse, so the fallback still catches it.
    expect(measurementValueAllowed("weight", "−5")).toBe(false);
  });
});

// A reversed blood pressure (120/130) and a unit-confusion weight (82.5 kg then a
// typed "181" meaning lb) were both saved silently. These pure helpers drive a SOFT confirmation
// (never a rejection — a genuine narrow reading or a real 20 kg change must stay loggable).
describe("looksSwapped (blood pressure entered systolic/diastolic reversed)", () => {
  it("flags a diastolic at or above the systolic", () => {
    expect(looksSwapped(120, 130)).toBe(true);
    expect(looksSwapped(120, 120)).toBe(true);
  });
  it("passes an ordinary reading", () => {
    expect(looksSwapped(120, 80)).toBe(false);
    expect(looksSwapped(90, 60)).toBe(false);
  });
});

describe("bigJump (a change too large to be a normal reading-to-reading move)", () => {
  it("flags a same-day weight jump that is really a unit confusion", () => {
    expect(bigJump("weight", 82.5, 260, 0)).toBe(true);
  });
  it("passes a normal month-over-month weight change", () => {
    expect(bigJump("weight", 82, 84, 30)).toBe(false);
  });
  it("passes a large but slow change over a long span", () => {
    expect(bigJump("weight", 82, 110, 400)).toBe(false);
  });
  it("does not flag metrics that legitimately swing (no table entry)", () => {
    expect(bigJump("blood_glucose", 4, 18, 0)).toBe(false);
  });
});

describe("altUnitHint (did-you-mean the other unit)", () => {
  it("suggests lb when the kg value would be a big jump but the lb reading is normal", () => {
    // Typed 181 with unit kg after a 82.5 kg reading; 181 lb = ~82.1 kg lands right by it.
    const hint = altUnitHint("weight", 181, "kg", 82.5);
    expect(hint).toEqual({ value: 181, unit: "lb" });
  });
  it("returns null when the entered reading is already plausible", () => {
    expect(altUnitHint("weight", 83, "kg", 82.5)).toBeNull();
  });
  it("returns null for a metric with no alternate units", () => {
    expect(altUnitHint("heart_rate", 400, "bpm", 70)).toBeNull();
  });
});

// The log dialogs' soft confirm against the series' OWN previous reading. The same
// vectors pin Android TwinLogicTest.kt `bigJumpNote_offers_the_other_unit_or_a_plain_confirm` and
// iOS TwinLogicTests.swift — keep the three in lockstep.
describe("bigJumpNote (the log dialog's big-change prompt)", () => {
  const T = 1_760_000_000_000;
  const DAY = 86_400_000;
  const hint = "That's a big change from your last reading. Did you mean 181 lb?";
  const plain = "That's a big change from your last reading. Save it if it's right.";

  it("offers the other unit for a unit slip, or a plain confirm for a big move", () => {
    expect(bigJumpNote("weight", 181, "kg", 82.5, "kg", T, T)).toBe(hint);
    expect(bigJumpNote("weight", 260, "kg", 82.5, "kg", T, T)).toBe(plain);
    expect(bigJumpNote("weight", 83.2, "kg", 82.5, "kg", T, T)).toBeNull();
  });

  it("allows for the days between the readings: a month allows 49.5 kg, one day does not", () => {
    expect(bigJumpNote("weight", 88, "kg", 82.5, "kg", T, T + 30 * DAY)).toBeNull();
    expect(bigJumpNote("weight", 88, "kg", 82.5, "kg", T, T)).toBe(plain);
  });

  it("calls a unit slip a unit slip however old the previous reading is", () => {
    expect(bigJumpNote("weight", 181, "kg", 82.5, "kg", T, T + 60 * DAY)).toBe(hint);
  });

  it("compares the previous reading in the canonical unit", () => {
    expect(bigJumpNote("weight", 83, "kg", 182, "lb", T, T)).toBeNull();
    expect(bigJumpNote("height", 5.7, "cm", 170, "cm", T, T)).toBe(
      "That's a big change from your last reading. Did you mean 5.7 ft?",
    );
  });

  it("reads a missing unit as the canonical one", () => {
    expect(bigJumpNote("weight", 181, null, 82.5, null, T, T)).toBe(hint);
  });

  it("never flags a metric that legitimately swings", () => {
    expect(bigJumpNote("blood_glucose", 18, "mmol/L", 4, "mmol/L", T, T)).toBeNull();
    expect(bigJumpNote("blood_pressure", 200, "mmHg", 120, "mmHg", T, T)).toBeNull();
  });
});

describe("hasJumpRule (gates the dialog's previous-reading fetch)", () => {
  it("is true only for the metrics the big-change check covers", () => {
    for (const m of ["weight", "height", "head_circumference"] as const) expect(hasJumpRule(m)).toBe(true);
    for (const m of ["blood_pressure", "blood_glucose", "other", "waist"] as const)
      expect(hasJumpRule(m)).toBe(false);
  });
});

import { measurementEntryRefusal, measurementRefusalMessage } from "./measurementBounds";
it("uses inclusive entered-unit endpoints and exact refusal copy",()=>{
  const unsupported=measurementEntryRefusal("blood_glucose",6,null,"zzz");
  expect(measurementRefusalMessage(unsupported!)).toBe("Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.");
  for(const v of [5.40546,1081.092]) expect(measurementEntryRefusal("blood_glucose",v,null,"mg/dL")).toBeNull();
  const hard=measurementEntryRefusal("blood_glucose",1081.0920001,null,"mg/dL");
  expect(measurementRefusalMessage(hard!)).toBe("Enter Blood glucose between 5.40546 and 1081.092 mg/dL.");
  expect(unusualNote(indexBounds(undefined),"blood_glucose",999,"mg/dL")).toBe("999 mg/dL is outside the usual entry range of 54.0546–360.364 mg/dL. Check the value and unit before saving.");
  expect(unusualNote(indexBounds(undefined),"blood_glucose",999,"mg/dL","999,0")).toContain("999,0 mg/dL");
  expect(measurementEntryRefusal("blood_pressure",16,40,"kPa")?.field).toBe("value2");
  expect(measurementEntryRefusal("other",-2,null,"cups")).toBeNull();
  expect(measurementEntryRefusal("inr",1.2,null," ")).toBeNull();
});

// Exercise the same literal parser vectors through the actual bounds/sign callers.
describe("measurement bounds strict decimal twins", () => {
  it.each(JSON.parse(PARSE_NUMBER_VECTORS_V1) as [string, number | null][])(
    "applies strict parsing to %j",
    (raw, expected) => {
      const allowed = expected === null ? !raw.includes("-") && !raw.includes("−") : expected >= 0;
      expect(measurementValueAllowed("weight", raw)).toBe(allowed);
      expect(measurementValueAllowed("other", raw)).toBe(true);
      // Custom measurements have no bounds, isolating the parser's refusal from hard limits.
      expect(measurementDraftError("other", raw, null, "widgets")).toEqual(
        expected === null ? { field: "value", message: DECIMAL_HINT } : null,
      );
      const decimalError = expected === null && raw.trim() ? DECIMAL_HINT : null;
      const inverted = expected !== null && expected > 5;
      expect(rangeFieldError(raw)).toBe(decimalError);
      expect(rangeBandError(false, raw, "5", "", "")).toBe(
        decimalError ?? (inverted ? "The low value must be less than the high value." : null),
      );
      expect(rangeBandError(true, "", "", raw, "5")).toBe(
        decimalError ?? (inverted ? "Diastolic low must be less than diastolic high." : null),
      );
      expect(rangeBandError(false, "", raw, "", "")).toBe(decimalError);
      expect(rangeBandError(true, "", "", "", raw)).toBe(decimalError);
      expect(rangeBandError(false, "", "", "", "", raw)).toBe(decimalError);
      expect(rangeBandError(false, "", "", raw, raw)).toBeNull();
    },
  );

  it.each(["", "   ", "\t\n", "\u00a0\u202f", "\ufeff"])("allows a blank optional range draft %j", (raw) => {
    expect(rangeFieldError(raw)).toBeNull();
    expect(rangeBandError(true, raw, raw, raw, raw, raw)).toBeNull();
  });

  it("refuses non-decimal text before reporting an inverted band", () => {
    expect(rangeBandError(true, "130", "90", "1e3", "80")).toBe(DECIMAL_HINT);
    expect(rangeBandError(false, "130", "90", "", "", "abc")).toBe(DECIMAL_HINT);
  });

  it.each([
    "../../../android/app/src/test/java/com/dossiermd/TwinLogicTest.kt",
    "../../../ios/DossierMDTests/TwinLogicTests.swift",
  ])("keeps the bounds vectors identical in %s", (path) => {
    const source = readFileSync(new URL(path, import.meta.url), "utf8");
    const table = source.match(/PARSE_NUMBER_VECTORS_V1 = #?"""\r?\n([\s\S]*?)\r?\n\s*"""#?/);
    expect(table?.[1]).toBe(PARSE_NUMBER_VECTORS_V1.trim());
  });
});
