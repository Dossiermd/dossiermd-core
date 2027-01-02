import { describe, expect, it } from "vitest";
import vectors from "../../../tests/fixtures/nutrient_interpretation.json";
import { effectiveTargets, resolvePreset } from "./dri";
import type { Measurement, Nutrients, NutritionGoal } from "./types";
import { civilNoonIso } from "./utils";
import {
  ageBand,
  NUTRIENT_UPPER_LIMITS,
  UPPER_LIMIT_VERSION,
  nutrientUpperLimit,
  nutrientDoseRatio,
  nutrientIntake,
  type FoodEvidence,
  type IntakeEvidenceRow,
  type SupplementEvidence,
  type ReferenceContext,
  type IntakeEvidence,
  type UpperLimitAssessment,
  consistency,
  dailyTotals,
  dayWithinTarget,
  emptyNutrients,
  ESTIMATED_SHARE_FLOOR,
  estimatedShare,
  expendedDailyKcal,
  expendedEnergyKcal,
  hydrationDailyMl,
  estimatedShareLine,
  foodSourceLabel,
  formatMass,
  formatNutrientValue,
  formatWater,
  hydrationMeasuredAt,
  hydrationMl,
  isApprox,
  isHydration,
  lowNutrients,
  massToDisplay,
  massUnit,
  nutrientGap,
  nutrientStatus,
  nutritionChartData,
  OFF_ATTRIBUTION,
  showsOffAttribution,
  waterFromDisplay,
  waterQuickAdds,
  waterToDisplay,
  waterUnit,
  nutrientAmount,
  trendTargetLabel,
  noFoodTitle,
  trendPeriodLabel,
} from "./nutrition";

const hydrationReading = (over: Partial<Measurement>): Measurement =>
  ({
    id: "m1",
    member_id: "p1",
    metric_type: "other",
    custom_metric: "hydration",
    measured_at: "2026-01-01T00:00:00Z",
    source: "manual",
    unit: "ml",
    value: 500,
    value2: null,
    notes: null,
    canonical_value: null, canonical_unit: null, canonical_status: "custom", canonical_version: 1,
    ...over,
  }) as Measurement;

describe("hydrationMeasuredAt (water log timestamp — never in the future)", () => {
  it("clamps to now when midday of today is still ahead (the before-noon bug)", () => {
    const day = "2026-07-09";
    const eightAmUtc = Date.parse(`${day}T08:00:00Z`); // logging at 08:00 UTC — noon is future
    const at = hydrationMeasuredAt(day, eightAmUtc);
    expect(Date.parse(at)).toBeLessThanOrEqual(eightAmUtc); // must not be in the future
    expect(at).toBe(new Date(eightAmUtc).toISOString());
  });

  it("anchors a past day to its midday so it files under that calendar date", () => {
    const now = Date.parse("2026-07-20T00:00:00Z");
    expect(hydrationMeasuredAt("2026-07-09", now)).toBe(civilNoonIso("2026-07-09"));
  });
});

describe("macro/mass units (g ↔ oz)", () => {
  it("labels + converts grams to the chosen system", () => {
    expect(massUnit("metric")).toBe("g");
    expect(massUnit("imperial")).toBe("oz");
    expect(massToDisplay(84, "metric")).toBe(84);
    expect(massToDisplay(84, "imperial")).toBe(3); // 84 / 28.3495 ≈ 2.96 → 3.0
    expect(massToDisplay(4, "imperial")).toBe(0.1); // small masses keep 1 dp (fibre 4 g)
    expect(formatMass(84, "metric")).toBe("84 g");
    expect(formatMass(84, "imperial")).toBe("3 oz");
  });
});

describe("water/hydration units (ml ↔ fl oz)", () => {
  it("labels + converts per system, round-tripping through ml", () => {
    expect(waterUnit("metric")).toBe("ml");
    expect(waterUnit("imperial")).toBe("fl oz");
    expect(waterToDisplay(2000, "metric")).toBe(2000);
    expect(waterToDisplay(2000, "imperial")).toBe(68); // 2000 / 29.5735 ≈ 67.6
    expect(waterFromDisplay(68, "imperial")).toBe(2011); // 68 * 29.5735 ≈ 2011
    expect(waterFromDisplay(500, "metric")).toBe(500);
    expect(formatWater(1250, "metric")).toBe("1,250 ml");
    expect(formatWater(1250, "imperial")).toBe("42 fl oz");
  });

  it("offers whole-unit quick-adds per system", () => {
    expect(waterQuickAdds("metric").map((q) => q.ml)).toEqual([200, 330, 500]);
    // imperial chips are labelled in fl oz but carry their ml equivalent for storage.
    const imp = waterQuickAdds("imperial");
    expect(imp.map((q) => q.label)).toEqual(["+8 fl oz", "+12 fl oz", "+16 fl oz"]);
    expect(imp[0].ml).toBe(Math.round(8 * 29.5735));
  });
});

describe("hydrationMl / isHydration (reading a logged hydration measurement)", () => {
  it("identifies a hydration reading by metric_type + custom_metric, case/space-insensitive", () => {
    expect(isHydration(hydrationReading({}))).toBe(true);
    expect(isHydration(hydrationReading({ custom_metric: " Hydration " }))).toBe(true);
    expect(isHydration(hydrationReading({ custom_metric: "steps" }))).toBe(false);
    expect(isHydration(hydrationReading({ metric_type: "weight", custom_metric: "hydration" }))).toBe(false);
  });

  it("adds up one source per day for water and calories burned", () => {
    const burned = (over: Partial<Measurement>) => hydrationReading({ custom_metric: "calories_burned", unit: "kcal", ...over });
    const phone = { source: "health_app" as const, source_app: null };
    const cloud = { source: "device" as const, source_app: "Fitbit" };
    expect(expendedDailyKcal([burned({ value: 2400, ...phone }), burned({ value: 2500, ...cloud })])).toBe(2500);
    expect(hydrationDailyMl([
      hydrationReading({ unit: "ml", value: 900, ...phone }), hydrationReading({ unit: "ml", value: 700, ...cloud }),
      hydrationReading({ unit: "ml", value: 250, source: "manual", source_app: null }),
    ])).toBe(950);
    // A cloud reading in another unit supplies nothing, so it does not win the day.
    expect(hydrationDailyMl([hydrationReading({ unit: "ml", value: 900, ...phone }), hydrationReading({ unit: "l", value: 1, ...cloud })])).toBe(900);
    expect(hydrationDailyMl([hydrationReading({ unit: "l", value: 1 })])).toBeNull();
  });

  it("hydration_and_expended_energy_keep_custom_scales_separate", () => {
    expect(hydrationMl(hydrationReading({ unit: "ml", value: 500 }))).toBe(500);
    for (const unit of ["l", "fl oz", "cups", null]) expect(hydrationMl(hydrationReading({ unit, value: 0.5 }))).toBeNull();
    expect(hydrationMl(hydrationReading({ unit: "ml", canonical_status: null }))).toBeNull();
    expect(expendedEnergyKcal(hydrationReading({metric_type:"calories_burned",custom_metric:null,value:418.4,unit:"kJ",canonical_value:100,canonical_unit:"kcal",canonical_status:"ready"}))).toBe(100);
    expect(expendedEnergyKcal(hydrationReading({custom_metric:"calories_burned",value:400,unit:"kJ"}))).toBeNull();
  });
});

describe("food provenance (twin: Android ui/Nutrients.kt, iOS UI/Nutrients.swift)", () => {
  it("treats only the two estimate sources as approximate", () => {
    expect(isApprox("text_estimate")).toBe(true);
    expect(isApprox("photo_estimate")).toBe(true);
    for (const s of ["manual", "catalog", "barcode", "preset", undefined, null, "nonsense"]) {
      expect(isApprox(s)).toBe(false);
    }
  });

  it("labels every source, and degrades a photo estimate with no photo", () => {
    expect(foodSourceLabel("photo_estimate")).toBe("Approximate — estimated from a photo");
    expect(foodSourceLabel("photo_estimate", false)).toBe("Approximate — estimated, re-logged");
    expect(foodSourceLabel("text_estimate")).toBe("Approximate — estimated from a description");
    expect(foodSourceLabel("barcode")).toBe("Barcode scan");
    expect(foodSourceLabel(undefined)).toBe("Typed in");
  });

  it("weights the estimated share by calories, not by row count", () => {
    const entries = [
      { nutrients: { calories: 300 }, source: "photo_estimate" },
      { nutrients: { calories: 100 }, source: "manual" },
      { nutrients: { calories: 100 }, source: "catalog" },
    ];
    // 300 of 500 kcal are estimated — 60%, even though only 1 of 3 rows is.
    expect(estimatedShare(entries)).toBeCloseTo(0.6, 10);
    expect(estimatedShareLine(estimatedShare(entries))).toBe(
      "~60% of these calories are estimated",
    );
  });

  it("is 0 for an empty or calorie-free day rather than dividing by zero", () => {
    expect(estimatedShare([])).toBe(0);
    expect(estimatedShare([{ nutrients: { calories: 0 }, source: "photo_estimate" }])).toBe(0);
  });

  it("says nothing below the floor", () => {
    expect(estimatedShareLine(0.04)).toBe("");
    expect(estimatedShareLine(ESTIMATED_SHARE_FLOOR)).toBe(
      "~5% of these calories are estimated",
    );
  });
});

describe("nutrient status (twin: Android ui/Nutrients.kt)", () => {
  it("treats a limit key as met at or under target, over above it", () => {
    expect(nutrientStatus("sodium_mg", 2000, 2300, true)).toBe("met");
    expect(nutrientStatus("sodium_mg", 2300, 2300, true)).toBe("met");
    expect(nutrientStatus("sodium_mg", 2400, 2300, true)).toBe("over");
  });

  it("marks an undeclared limit key untracked — an absent-data zero is not a verified pass", () => {
    // Open Food Facts carries essentially no cholesterol data, so "0/300mg — On target" on a
    // fresh install would be a confident claim the diary can't support.
    expect(nutrientStatus("cholesterol_mg", 0, 300, false)).toBe("untracked");
  });

  it("treats a DECLARED limit key at zero as a genuine pass", () => {
    expect(nutrientStatus("cholesterol_mg", 0, 300, true)).toBe("met");
  });

  it("bands a goal key at 90% and 50% of target", () => {
    expect(nutrientStatus("calcium_mg", 800, 800, true)).toBe("met");
    expect(nutrientStatus("calcium_mg", 720, 800, true)).toBe("met"); // exactly 90%
    expect(nutrientStatus("calcium_mg", 600, 800, true)).toBe("partial");
    expect(nutrientStatus("calcium_mg", 400, 800, true)).toBe("partial"); // exactly 50%
    expect(nutrientStatus("calcium_mg", 100, 800, true)).toBe("low");
  });

  it("marks an undeclared goal key untracked rather than 0%", () => {
    // The catalog carries no micronutrient data on a fresh install; claiming the user
    // consumed 0% of their calcium would be a lie about their diet.
    expect(nutrientStatus("calcium_mg", 0, 800, false)).toBe("untracked");
  });

  it("is met when no usable target exists", () => {
    expect(nutrientStatus("zinc_mg", 5, undefined, true)).toBe("met");
    expect(nutrientStatus("zinc_mg", 5, 0, true)).toBe("met");
  });
});

describe("nutrientGap", () => {
  it("reports what remains toward a goal", () => {
    expect(nutrientGap("calcium_mg", 600, 800)).toBe(200);
    expect(nutrientGap("calcium_mg", 900, 800)).toBe(0);
  });

  it("reports the overshoot on a limit key", () => {
    expect(nutrientGap("sodium_mg", 2500, 2300)).toBe(200);
    expect(nutrientGap("sodium_mg", 1000, 2300)).toBe(0);
  });

  it("is zero without a usable target", () => {
    expect(nutrientGap("iron_mg", 5, undefined)).toBe(0);
  });
});

describe("formatNutrientValue (twin: Android fmtNutrient)", () => {
  it("rounds to a whole number at 100 and above", () => {
    expect(formatNutrientValue(2350.6)).toBe("2351");
    expect(formatNutrientValue(100)).toBe("100");
  });

  it("keeps one decimal place below 100", () => {
    expect(formatNutrientValue(2.44)).toBe("2.4");
    expect(formatNutrientValue(99.96)).toBe("100"); // rounds up to the next band's format
  });
});

describe("lowNutrients", () => {
  const declaredAll = () => true;

  it("lists shortfalls worst-first as a fraction of target", () => {
    const values = { ...emptyNutrients(), calcium_mg: 200, magnesium_mg: 300, zinc_mg: 9 };
    const targets = { calcium_mg: 800, magnesium_mg: 375, zinc_mg: 10 };
    // calcium 25% < magnesium 80% ; zinc is 90% = met, so excluded
    expect(lowNutrients(values, targets, declaredAll)).toEqual(["calcium_mg", "magnesium_mg"]);
  });

  it("excludes limit keys and untracked keys", () => {
    const values = { ...emptyNutrients(), sodium_mg: 0, calcium_mg: 0 };
    const targets = { sodium_mg: 2300, calcium_mg: 800 };
    expect(lowNutrients(values, targets, () => false)).toEqual([]);
  });
});

describe("dailyTotals", () => {
  const entry = (logged_on: string, calories: number) => ({
    logged_on,
    nutrients: { ...emptyNutrients(), calories },
  });

  it("zero-fills days with nothing logged and flags them unlogged", () => {
    const out = dailyTotals([entry("2026-08-03", 500)], "2026-08-01", "2026-08-03");
    expect(out.map((d) => d.day)).toEqual(["2026-08-01", "2026-08-02", "2026-08-03"]);
    expect(out.map((d) => d.logged)).toEqual([false, false, true]);
    expect(out[2].nutrients.calories).toBe(500);
    expect(out[0].nutrients.calories).toBe(0);
  });

  it("sums multiple entries on the same day", () => {
    const out = dailyTotals(
      [entry("2026-08-01", 300), entry("2026-08-01", 250)],
      "2026-08-01",
      "2026-08-01",
    );
    expect(out).toHaveLength(1);
    expect(out[0].nutrients.calories).toBe(550);
  });

  it("crosses a month boundary without drifting", () => {
    const out = dailyTotals([], "2026-08-30", "2026-09-01");
    expect(out.map((d) => d.day)).toEqual(["2026-08-30", "2026-08-31", "2026-09-01"]);
  });
});

describe("dayWithinTarget", () => {
  const day = (n: Partial<Nutrients>) => ({ ...emptyNutrients(), ...n });

  it("bands calories either side of target", () => {
    const targets = { calories: 2000 };
    expect(dayWithinTarget(day({ calories: 2000 }), targets, "calories")).toBe(true);
    expect(dayWithinTarget(day({ calories: 1800 }), targets, "calories")).toBe(true);
    expect(dayWithinTarget(day({ calories: 2200 }), targets, "calories")).toBe(true);
    expect(dayWithinTarget(day({ calories: 1700 }), targets, "calories")).toBe(false);
    expect(dayWithinTarget(day({ calories: 2400 }), targets, "calories")).toBe(false);
  });

  it("passes a limit key at or under target and a goal key at or above 90%", () => {
    expect(dayWithinTarget(day({ sodium_mg: 2300 }), { sodium_mg: 2300 }, "sodium_mg")).toBe(true);
    expect(dayWithinTarget(day({ sodium_mg: 2500 }), { sodium_mg: 2300 }, "sodium_mg")).toBe(false);
    expect(dayWithinTarget(day({ fiber_g: 27 }), { fiber_g: 28 }, "fiber_g")).toBe(true);
    expect(dayWithinTarget(day({ fiber_g: 10 }), { fiber_g: 28 }, "fiber_g")).toBe(false);
  });

  it("is false without a usable target", () => {
    expect(dayWithinTarget(day({ calories: 2000 }), {}, "calories")).toBe(false);
  });
});

describe("consistency", () => {
  it("counts logged days and on-target days separately", () => {
    // Two figures, never one: a day you forgot to log is not a day you blew your target,
    // but hiding it would let a single logged day read as a perfect streak.
    const days = dailyTotals(
      [
        { logged_on: "2026-08-01", nutrients: { ...emptyNutrients(), calories: 2000 } },
        { logged_on: "2026-08-02", nutrients: { ...emptyNutrients(), calories: 3000 } },
      ],
      "2026-08-01",
      "2026-08-03",
    );
    expect(consistency(days, { calories: 2000 }, "calories")).toEqual({
      totalDays: 3,
      loggedDays: 2,
      withinTarget: 1,
    });
  });
});

describe("nutritionChartData", () => {
  it("emits one synthetic measurement per day, stamped at midday", () => {
    const days = dailyTotals(
      [{ logged_on: "2026-08-01", nutrients: { ...emptyNutrients(), calcium_mg: 600 } }],
      "2026-08-01",
      "2026-08-01",
    );
    const out = nutritionChartData(days, "calcium_mg", "mem_1");
    expect(out).toHaveLength(1);
    expect(out[0]).toMatchObject({
      member_id: "mem_1",
      metric_type: "other",
      custom_metric: "nutrition_calcium_mg",
      unit: "mg",
      measured_at: civilNoonIso("2026-08-01"),
      value: 600,
    });
  });

  it("omits an unlogged day instead of plotting it as zero (worked example twinned with Android)", () => {
    // The middle day here (2026-08-21) has no entry at all — mirrors Android
    // TwinLogicTest.nutrition_chart_data_omits_an_unlogged_day_instead_of_plotting_it_as_zero
    // byte-for-byte (same dates, same calorie values).
    const days = dailyTotals(
      [
        { logged_on: "2026-08-20", nutrients: { ...emptyNutrients(), calories: 1800 } },
        { logged_on: "2026-08-22", nutrients: { ...emptyNutrients(), calories: 2000 } },
      ],
      "2026-08-20",
      "2026-08-22",
    );
    expect(days).toHaveLength(3); // the unlogged day is still IN the daily-totals series…
    expect(days[1].logged).toBe(false);
    const out = nutritionChartData(days, "calories", "mem_1");
    expect(out).toHaveLength(2); // …but never reaches the chart, so it renders as a gap.
    expect(out[0].value).toBe(1800);
    expect(out[1].value).toBe(2000);
  });
});

// Twin of Android TwinLogicTest / iOS TwinLogicTests "Open Food Facts attribution".
describe("Open Food Facts attribution (ODbL credit)", () => {
  it("shows only when an Open Food Facts product is on screen", () => {
    expect(showsOffAttribution([{ source: "usda" }, { source: "off" }])).toBe(true);
    expect(showsOffAttribution([{ source: "seed" }, { source: "custom" }, {}])).toBe(false);
    expect(showsOffAttribution([])).toBe(false);
  });
  it("keeps the credit copy identical across clients", () => {
    expect(OFF_ATTRIBUTION).toBe("Product data from Open Food Facts (ODbL)");
  });
});

// The same reviewable literals are loaded by Python, Kotlin and Swift.
describe("nutrient reference upper limits", () => {
  it("matches every descriptor field, including form/scope and source URLs", () => {
    expect(UPPER_LIMIT_VERSION).toBe(vectors.version);
    expect(NUTRIENT_UPPER_LIMITS).toEqual(vectors.references);
  });

  it.each(vectors.upper_cases)("$id", (c) => {
    const context = c.context as ReferenceContext;
    expect(ageBand(context), c.id).toBe(c.age_band);
    const result = nutrientUpperLimit(c.key as keyof Nutrients, context,
      c.evidence as IntakeEvidence, c.basis as UpperLimitAssessment["basis"]);
    expect(result.basis, c.id).toBe(c.basis);
    expect({ status: result.status, amount: result.amount, reason: result.reason,
      reference_amount: result.reference?.amount ?? null,
      reference_scope: result.reference?.scope ?? null }, c.id).toEqual(c.expected);
  });

  it("keeps the upper limit independent of presets and a higher personal goal", () => {
    expect(resolvePreset(undefined, "US")).toBe("us");
    expect(effectiveTargets(undefined, "US").vitamin_d_iu).toBe(800);
    expect(effectiveTargets(undefined, "GB").vitamin_d_iu).toBe(200);
    expect(effectiveTargets(undefined, "NP").vitamin_d_iu).toBe(600);
    const goal: NutritionGoal = { member_id: "m", water_target_ml: 2000,
      calorie_target: 2000, protein_g: 50, carbs_g: 275, fat_g: 78,
      nutrient_targets: { vitamin_d_iu: 10000 }, dri_preset: "us" };
    expect(effectiveTargets(goal).vitamin_d_iu).toBe(10000);
    const c = vectors.upper_cases.find((c) => c.id === "U03")!;
    expect(nutrientUpperLimit("vitamin_d_iu", c.context as ReferenceContext,
      c.evidence as IntakeEvidence, "recorded")).toMatchObject({ status: "above",
      reference: { amount: 4000 } });
    expect(4000 / effectiveTargets(undefined, "US").vitamin_d_iu! * 100).toBe(500);
  });

  it("uses explicit frozen rows without silently selecting bundled references", () => {
    const c = vectors.upper_cases[0];
    const context = c.context as ReferenceContext;
    expect(nutrientUpperLimit("vitamin_d_iu", context, c.evidence as IntakeEvidence,
      "recorded", [])).toMatchObject({ status: "not_established", reason: "no_reference", reference: null });
    expect(nutrientUpperLimit("vitamin_d_iu", context, c.evidence as IntakeEvidence,
      "recorded", NUTRIENT_UPPER_LIMITS.map((r) => ({ ...r })))).toEqual(
        nutrientUpperLimit("vitamin_d_iu", context, c.evidence as IntakeEvidence, "recorded"));
  });
});

// Recorded doses, planned doses and food stay separate. The same dose_cases and
// day_cases are run by NutrientInterpretationTest.kt and NutrientInterpretationTests.swift.
describe("recorded-dose evidence", () => {
  type DayCase = {
    id: string; day: string; zone: string; foods: FoodEvidence[]; supplements: SupplementEvidence[];
    intakes: IntakeEvidenceRow[]; complete: boolean; expected: IntakeEvidence;
  };
  const dayCases = vectors.day_cases as unknown as DayCase[];

  it.each(vectors.dose_cases)("dose ratio $id", (c) => {
    expect(nutrientDoseRatio(c.override, c.dose, c.dose_unit)).toBe(c.expected);
  });
  it.each(dayCases)("dated evidence $id", (c) => {
    expect(nutrientIntake(c.day, c.zone, c.foods, c.supplements, c.intakes, c.complete))
      .toEqual(c.expected);
  });

  it("a planned dose never becomes a recorded one, and the UL compares them apart", () => {
    const c = dayCases.find((d) => d.id === "E01")!;
    const evidence = nutrientIntake(c.day, c.zone, c.foods, c.supplements, c.intakes, c.complete);
    const adult: ReferenceContext = { as_of: "2026-10-16", birth_date: "1980-01-02",
      birth_year: null, population: "general_adult" };
    expect(nutrientUpperLimit("vitamin_d_iu", adult, evidence, "recorded"))
      .toMatchObject({ status: "within", amount: 1000 });
    expect(nutrientUpperLimit("vitamin_d_iu", adult, evidence, "planned"))
      .toMatchObject({ status: "above", amount: 5000 });
  });

  it("an unquantified recorded dose withholds within but not a known excess", () => {
    const c = dayCases.find((d) => d.id === "E17")!;
    const evidence = nutrientIntake(c.day, c.zone, c.foods, c.supplements, c.intakes, c.complete);
    const adult: ReferenceContext = { as_of: "2026-10-16", birth_date: "1980-01-02",
      birth_year: null, population: "general_adult" };
    expect(nutrientUpperLimit("vitamin_d_iu", adult, evidence, "recorded"))
      .toMatchObject({ status: "not_assessable", reason: "intake_incomplete" });
    const known = { ...evidence, recorded_supplements: { vitamin_d_iu: 5000 } };
    expect(nutrientUpperLimit("vitamin_d_iu", adult, known, "recorded"))
      .toMatchObject({ status: "above" });
  });
});

// TWIN: Android TwinLogicTest / iOS NutritionTrendsTests.
describe("nutrient amounts on the trends page", () => {
  it("follow the food units for protein, carbs and fat only", () => {
    expect(nutrientAmount("calories", 2008.4, "imperial")).toBe("2,008 kcal");
    expect(nutrientAmount("protein_g", 92.4, "metric")).toBe("92 g");
    expect(nutrientAmount("protein_g", 92.4, "imperial")).toBe("3.3 oz");
    expect(nutrientAmount("iron_mg", 2.44, "imperial")).toBe("2.4 mg");
    expect(nutrientAmount("sodium_mg", 1499.6, "metric")).toBe("1,500 mg");
  });
  it("name a limit as a limit", () => {
    expect(trendTargetLabel("sodium_mg", 2300, "metric")).toBe("Limit 2,300 mg");
    expect(trendTargetLabel("fiber_g", 28, "metric")).toBe("Target 28 g");
  });
  it("name the period", () => {
    expect(noFoodTitle(7, false)).toBe("No food logged in these 7 days");
    expect(noFoodTitle(7, true)).toBe("No food logged in this period");
    expect(trendPeriodLabel("2026-10-01", "2026-10-15", 15, true)).toBe("15 days");
    expect(trendPeriodLabel("2026-10-01", "2026-10-01", 1, true)).toBe("1 day");
  });
});
