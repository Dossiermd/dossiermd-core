import { countedInDayTotal } from "@/lib/dayTotals";
import { plannedDoses, scheduleOf, type DoseSchedule } from "@/lib/doseSchedule";
import { measurementForComputation } from "@/lib/units";
import { formatReadingValue } from "@/lib/schedule";
import { civilNoonIso, formatDate, isoDateInZone, parseNumber, validZone } from "@/lib/utils";
import type { Meal, Measurement, NutritionUnits, Nutrients } from "@/lib/types";

/** The macro nutrient keys in display order — what the food form/summaries show. */
export const NUTRIENT_KEYS: (keyof Nutrients)[] = [
  "calories",
  "protein_g",
  "carbs_g",
  "fat_g",
  "saturated_fat_g",
  "fiber_g",
  "sugar_g",
  "sodium_mg",
  "cholesterol_mg",
  "potassium_mg",
];

/** Micronutrients (vitamins + minerals) — extra, behind a disclosure in the food form. */
export const MICRONUTRIENT_KEYS: (keyof Nutrients)[] = [
  "vitamin_a_ug",
  "vitamin_c_mg",
  "vitamin_d_iu",
  "vitamin_b12_ug",
  "folate_ug",
  "iron_mg",
  "calcium_mg",
  "magnesium_mg",
  "zinc_mg",
];

/** Every nutrient key (macros then micros) — used for summing/scaling + the unified view. */
export const ALL_NUTRIENT_KEYS: (keyof Nutrients)[] = [...NUTRIENT_KEYS, ...MICRONUTRIENT_KEYS];

export const NUTRIENT_LABELS: Record<keyof Nutrients, string> = {
  calories: "Calories",
  protein_g: "Protein",
  carbs_g: "Carbs",
  fat_g: "Fat",
  saturated_fat_g: "Saturated fat",
  fiber_g: "Fiber",
  sugar_g: "Sugar",
  sodium_mg: "Sodium",
  cholesterol_mg: "Cholesterol",
  potassium_mg: "Potassium",
  vitamin_a_ug: "Vitamin A",
  vitamin_c_mg: "Vitamin C",
  vitamin_d_iu: "Vitamin D",
  vitamin_b12_ug: "Vitamin B12",
  folate_ug: "Folate",
  iron_mg: "Iron",
  calcium_mg: "Calcium",
  magnesium_mg: "Magnesium",
  zinc_mg: "Zinc",
};

export const NUTRIENT_UNITS: Record<keyof Nutrients, string> = {
  calories: "kcal",
  protein_g: "g",
  carbs_g: "g",
  fat_g: "g",
  saturated_fat_g: "g",
  fiber_g: "g",
  sugar_g: "g",
  sodium_mg: "mg",
  cholesterol_mg: "mg",
  potassium_mg: "mg",
  vitamin_a_ug: "µg",
  vitamin_c_mg: "mg",
  vitamin_d_iu: "IU",
  vitamin_b12_ug: "µg",
  folate_ug: "µg",
  iron_mg: "mg",
  calcium_mg: "mg",
  magnesium_mg: "mg",
  zinc_mg: "mg",
};

/** The default meal slots when a person hasn't customised their meal structure. */
export const MEALS: Meal[] = ["breakfast", "lunch", "dinner", "snack"];

const DEFAULT_MEAL_LABELS: Record<string, string> = {
  breakfast: "Breakfast",
  lunch: "Lunch",
  dinner: "Dinner",
  snack: "Snacks",
};

/** Display label for a meal slot — the known default label, else the name title-cased. */
export function mealLabel(m: string): string {
  return DEFAULT_MEAL_LABELS[m] ?? (m ? m.charAt(0).toUpperCase() + m.slice(1) : m);
}

/** The meal slots to show for a person: their custom `NutritionGoal.meals`, else the defaults. */
export function mealsFor(goal?: { meals?: string[] | null } | null): string[] {
  return goal?.meals && goal.meals.length > 0 ? goal.meals : MEALS;
}

export function emptyNutrients(): Nutrients {
  const out = {} as Nutrients;
  for (const k of ALL_NUTRIENT_KEYS) out[k] = 0;
  return out;
}

/** Multiply every nutrient by a number of servings. */
export function scaleNutrients(n: Nutrients, qty: number): Nutrients {
  const out = emptyNutrients();
  for (const k of ALL_NUTRIENT_KEYS) out[k] = Math.round((n[k] ?? 0) * qty * 100) / 100;
  return out;
}

/** Sum a list of nutrient sets (e.g. a day's worth, or a meal's). */
export function sumNutrients(list: Nutrients[]): Nutrients {
  const out = emptyNutrients();
  for (const n of list) for (const k of ALL_NUTRIENT_KEYS) out[k] += n[k] ?? 0;
  for (const k of ALL_NUTRIENT_KEYS) out[k] = Math.round(out[k] * 10) / 10;
  return out;
}

/** Which source the Nutrients breakdown reflects: food only, supplements only, or both.
 *  Combined is the default. Twin: Android `ui/Nutrients.kt` `NUTRITION_SOURCES`. */
export type NutritionSource = "combined" | "food" | "supplements";

/** Calories implied by macros (4/4/9) — used to show a macro % breakdown. */
export function macroCalories(n: Nutrients): { protein: number; carbs: number; fat: number } {
  return { protein: n.protein_g * 4, carbs: n.carbs_g * 4, fat: n.fat_g * 9 };
}

// --- Food units (metric / imperial) -----------------------------------------
// Display-only conversion of serving sizes. Calories stay kcal and macros stay
// grams in BOTH systems — we only convert the *serving unit* of measure.

const G_PER_OZ = 28.3495;
export const ML_PER_FLOZ = 29.5735;

/** The base serving unit a custom food defaults to in each system. */
export function baseServingUnit(system: NutritionUnits): string {
  return system === "imperial" ? "oz" : "g";
}

const round1 = (n: number) => Math.round(n * 10) / 10;

/**
 * Convert a serving size to the chosen unit system for *display/entry only*.
 * g<->oz and ml<->fl oz are converted; every other unit (cup, slice, medium,
 * capsule, tablet, IU, mg, mcg, serving…) passes through unchanged. Rounds to 1dp.
 */
export function convertServing(
  value: number,
  unit: string,
  system: NutritionUnits,
): { value: number; unit: string } {
  const u = unit.trim().toLowerCase();
  if (system === "imperial") {
    if (u === "g") return { value: round1(value / G_PER_OZ), unit: "oz" };
    if (u === "ml") return { value: round1(value / ML_PER_FLOZ), unit: "fl oz" };
  } else {
    if (u === "oz") return { value: round1(value * G_PER_OZ), unit: "g" };
    if (u === "fl oz" || u === "floz") return { value: round1(value * ML_PER_FLOZ), unit: "ml" };
  }
  return { value: round1(value), unit };
}

/** "120 g" / "4.2 oz" — a serving size shown in the chosen system. */
export function formatServing(value: number, unit: string, system: NutritionUnits): string {
  const c = convertServing(value, unit, system);
  return `${c.value} ${c.unit}`;
}

// --- Water / hydration (metric ml / imperial fl oz) --------------------------
// Water is stored in ml everywhere (readings + the goal target); these convert for
// display/entry only. TWIN: Android ui/NutritionScreen.kt water helpers.

/** A soft daily reference (ml) used ONLY to fill the water glass when the user has set no
 *  target (target 0 = "no goal"). It is never presented as a goal — no %, no progress bar,
 *  no target line — it just keeps the glass a useful "how much today" gauge instead of sitting
 *  empty. ~2 L is the common general-hydration guideline. TWIN: Android WATER_VISUAL_REFERENCE_ML. */
export const WATER_VISUAL_REFERENCE_ML = 2000;

/** The hydration unit label for the chosen system. */
export function waterUnit(system: NutritionUnits): string {
  return system === "imperial" ? "fl oz" : "ml";
}

/** ml → the number shown in the chosen system's unit (rounded to a whole unit). */
export function waterToDisplay(ml: number, system: NutritionUnits): number {
  return system === "imperial" ? Math.round(ml / ML_PER_FLOZ) : Math.round(ml);
}

/** A value entered in the chosen system's unit → ml (for storage). */
export function waterFromDisplay(value: number, system: NutritionUnits): number {
  return system === "imperial" ? Math.round(value * ML_PER_FLOZ) : Math.round(value);
}

/** "1,250 ml" / "42 fl oz" — a hydration amount shown in the chosen system. */
export function formatWater(ml: number, system: NutritionUnits): string {
  return `${waterToDisplay(ml, system).toLocaleString()} ${waterUnit(system)}`;
}

/** `formatWater`, with a litre or more as "1.64 L". Twin: Android `formatWaterSummary`, iOS. */
export function formatWaterSummary(ml: number, system: NutritionUnits): string {
  return system === "metric" && ml >= 1000 ? `${Math.round(ml / 10) / 100} L` : formatWater(ml, system);
}

/** The selected ml subseries only. Custom units remain separate, including l/fl oz.
 * TWIN: Android `hydrationMl` in `ui/NutritionScreen.kt`. */
export function hydrationMl(m: Measurement): number | null {
  const checked = measurementForComputation(m);
  return checked && isHydration(checked) && checked.unit === "ml" ? checked.value : null;
}

/** The selected kcal expenditure subseries; kJ and blank custom units are separate. */
export function expendedEnergyKcal(m: Measurement): number | null {
  const checked = measurementForComputation(m);
  return checked && checked.unit === "kcal" &&
    (checked.metric_type === "calories_burned" || (checked.metric_type === "other" && checked.custom_metric === "calories_burned"))
    ? checked.value : null;
}

/** One day's readings → its total, from one automatic source (ADR-0076); null without a usable one. */
function dayTotal(rows: Measurement[], amount: (m: Measurement) => number | null): number | null {
  const counted = countedInDayTotal(rows.filter((m) => amount(m) != null), () => "");
  return counted.length ? counted.reduce((sum, m) => sum + (amount(m) ?? 0), 0) : null;
}

/** One day's water in ml. TWIN: Android `hydrationDailyMl` ↔ iOS. */
export const hydrationDailyMl = (rows: Measurement[]) => dayTotal(rows, hydrationMl);

/** One day's kcal burned. TWIN: Android `expendedDailyKcal` ↔ iOS. */
export const expendedDailyKcal = (rows: Measurement[]) => dayTotal(rows, expendedEnergyKcal);

/** Whether a measurement is a hydration reading (metric "other", custom series "hydration"). */
export const isHydration = (m: Measurement) =>
  m.metric_type === "other" && (m.custom_metric ?? "").trim().toLowerCase() === "hydration";

// --- Macro / mass amounts (metric g / imperial oz) --------------------------
// Nutrients are stored in grams; these convert the DISPLAYED amount for the diary
// summary so the "Food & nutrition units" setting is respected there too. (Sodium etc.
// stay mg — there's no imperial small-mass unit.) TWIN: Android massUnit/massToDisplay.

/** The macro/mass unit label for the chosen system. */
export function massUnit(system: NutritionUnits): string {
  return system === "imperial" ? "oz" : "g";
}

/** grams → the number shown in the chosen system (g whole, oz to 1 dp). */
export function massToDisplay(grams: number, system: NutritionUnits): number {
  return system === "imperial" ? round1(grams / G_PER_OZ) : Math.round(grams);
}

/** "84 g" / "3 oz" — a macro/mass amount shown in the chosen system. */
export function formatMass(grams: number, system: NutritionUnits): string {
  return `${massToDisplay(grams, system)} ${massUnit(system)}`;
}

/**
 * The `measured_at` (ISO-8601 UTC) for a manually-logged hydration reading on `day`
 * (YYYY-MM-DD). Anchored to **midday of that day in the account's zone** so the reading files under the right
 * calendar date, but **clamped to now** so it's never in the future — logging before midday
 * would otherwise be rejected by the server's no-future-readings rule (the "water could not be
 * logged" bug). TWIN: Android `hydrationMeasuredAt`.
 */
export function hydrationMeasuredAt(day: string, nowMs: number = Date.now()): string {
  // From UTC+13 on, local noon is still the UTC day before, and the server's day buckets are UTC days.
  const inBothDays = Math.max(Date.parse(civilNoonIso(day)), Date.parse(`${day}T00:00:00Z`));
  return new Date(Math.min(inBothDays, nowMs)).toISOString();
}

/** The quick-add chips offered for one-tap logging, in each system (label + ml). */
export function waterQuickAdds(system: NutritionUnits): { label: string; ml: number }[] {
  return system === "imperial"
    ? [
        { label: "+8 fl oz", ml: Math.round(8 * ML_PER_FLOZ) },
        { label: "+12 fl oz", ml: Math.round(12 * ML_PER_FLOZ) },
        { label: "+16 fl oz", ml: Math.round(16 * ML_PER_FLOZ) },
      ]
    : [
        { label: "+200 ml", ml: 200 },
        { label: "+330 ml", ml: 330 },
        { label: "+500 ml", ml: 500 },
      ];
}

/** The macros the nutrition trend chart can switch between. */
export const TREND_MACROS: { key: keyof Nutrients; label: string; unit: string }[] = [
  { key: "calories", label: "Calories", unit: "kcal" },
  { key: "protein_g", label: "Protein", unit: "g" },
  { key: "carbs_g", label: "Carbs", unit: "g" },
  { key: "fat_g", label: "Fat", unit: "g" },
];

/* ---------------------------------------------------------------------------------------
 * Nutrient status vs a daily reference intake.
 *
 * Twins: Android `ui/Nutrients.kt` ↔ iOS `UI/Nutrients.swift` — same names and thresholds.
 * Pure (the offline viewer imports this module directly).
 * ------------------------------------------------------------------------------------- */

/** Resolved daily targets, as produced by `effectiveTargets` in `@/lib/dri`. */
export type NutrientTargets = Partial<Record<keyof Nutrients, number>>;

/** Nutrients where staying UNDER target is the goal — going over is the failure. */
export const LIMIT_KEYS: ReadonlySet<keyof Nutrients> = new Set<keyof Nutrients>([
  "saturated_fat_g",
  "sugar_g",
  "sodium_mg",
  "cholesterol_mg",
]);

/**
 * The macros the Nutrients section shows — everything in `NUTRIENT_KEYS` except calories,
 * protein, carbs and fat, which already have their own bars in the page's DailySummary.
 * Previously duplicated file-private as `SECONDARY_MACROS` in three targets dialogs.
 */
export const SECONDARY_MACRO_KEYS: (keyof Nutrients)[] = [
  "saturated_fat_g",
  "fiber_g",
  "sugar_g",
  "sodium_mg",
  "cholesterol_mg",
  "potassium_mg",
];

/** The 15 keys the Nutrients section renders: secondary macros, then vitamins + minerals. */
export const TRACKED_NUTRIENT_KEYS: (keyof Nutrients)[] = [
  ...SECONDARY_MACRO_KEYS,
  ...MICRONUTRIENT_KEYS,
];

/** At or above this fraction of target, a goal nutrient counts as met. */
export const GOAL_MET_FRACTION = 0.9;
/** At or above this fraction of target, a goal nutrient is partially met rather than low. */
export const GOAL_PARTIAL_FRACTION = 0.5;
/** Preserves the pre-existing `total > target * 1.001` limit comparison. */
export const LIMIT_TOLERANCE = 1.001;
/** Calories count as on-target within this fraction either side (matches nutritionVerdict). */
export const CALORIE_BAND = 0.1;

export type NutrientStatus = "over" | "met" | "partial" | "low" | "untracked";

/**
 * How one nutrient is doing against its target.
 *
 * `declared` means at least one contributing source (a food entry or a supplement) reported
 * a non-zero amount for this key. It exists because the food catalog carries NO micronutrient
 * data until an operator runs `import-usda` — so a zero is almost always "nothing we logged
 * knows about this nutrient", not "you consumed none of it". Limit keys are NOT exempt from
 * this: "zero sodium is a genuine pass" only holds if the diary is actually complete, and on
 * a catalog with no cholesterol data (Open Food Facts carries essentially none) a confident
 * "On target" at 0/300mg is a claim the data can't support — so an undeclared limit key reads
 * `untracked` too, same as an undeclared goal key.
 */
export function nutrientStatus(
  key: keyof Nutrients,
  value: number,
  target: number | undefined,
  declared: boolean,
): NutrientStatus {
  if (LIMIT_KEYS.has(key)) {
    if (!declared) return "untracked";
    if (target == null || target <= 0) return "met";
    return value > target * LIMIT_TOLERANCE ? "over" : "met";
  }
  if (!declared) return "untracked";
  if (target == null || target <= 0) return "met";
  if (value >= target * GOAL_MET_FRACTION) return "met";
  if (value >= target * GOAL_PARTIAL_FRACTION) return "partial";
  return "low";
}

/**
 * The distance still to close: how much of a goal nutrient remains, or how far a limit
 * nutrient has overshot. Always >= 0 — a satisfied nutrient has no gap.
 */
export function nutrientGap(
  key: keyof Nutrients,
  value: number,
  target: number | undefined,
): number {
  if (target == null || target <= 0) return 0;
  if (LIMIT_KEYS.has(key)) return Math.max(0, value - target);
  return Math.max(0, target - value);
}

/**
 * A nutrient amount, display-rounded: whole numbers at 100+ (nobody needs "2350.6 mg"), one
 * decimal place below that (small amounts like "2.4 µg" B12 need the precision). Used for
 * every nutrient/gap/target figure the Nutrients section shows — one place so the app and the
 * offline archive viewer render the same "X to go" number. Twin: Android `fmtNutrient` in
 * `ui/Nutrients.kt`.
 */
export function formatNutrientValue(v: number): string {
  return v >= 100 ? `${Math.round(v)}` : `${Math.round(v * 10) / 10}`;
}

/**
 * Tracked goal nutrients that fell short, worst first as a fraction of target — so 25% of
 * calcium ranks above 80% of magnesium. Limit keys and untracked keys are never "low",
 * which is what keeps a fresh install (no micro data) from reporting nine shortfalls.
 */
export function lowNutrients(
  values: Nutrients,
  targets: NutrientTargets,
  declared: (key: keyof Nutrients) => boolean,
): (keyof Nutrients)[] {
  return TRACKED_NUTRIENT_KEYS.filter((k) => {
    if (LIMIT_KEYS.has(k)) return false;
    const status = nutrientStatus(k, values[k] ?? 0, targets[k], declared(k));
    return status === "low" || status === "partial";
  }).sort((a, b) => {
    const fa = (values[a] ?? 0) / (targets[a] || 1);
    const fb = (values[b] ?? 0) / (targets[b] || 1);
    return fa - fb;
  });
}

const WEIGHED_MACROS: ReadonlySet<keyof Nutrients> = new Set<keyof Nutrients>(["protein_g", "carbs_g", "fat_g"]);

/** The unit one nutrient is shown in: protein, carbs and fat follow the family's food units.
 *  Twin: Android `nutrientDisplayUnit`, iOS. */
export function nutrientDisplayUnit(key: keyof Nutrients, system: NutritionUnits): string {
  return WEIGHED_MACROS.has(key) ? massUnit(system) : NUTRIENT_UNITS[key];
}

/** An amount in `nutrientDisplayUnit`, unrounded, for plotting. Twin: Android, iOS. */
export function nutrientToDisplay(key: keyof Nutrients, value: number, system: NutritionUnits): number {
  return system === "imperial" && WEIGHED_MACROS.has(key) ? value / G_PER_OZ : value;
}

/** One nutrient's amount as text: "2,008 kcal", "92 g", "18.3 mg". Twin: Android, iOS. */
export function nutrientAmount(key: keyof Nutrients, value: number, system: NutritionUnits): string {
  if (WEIGHED_MACROS.has(key)) return formatMass(value, system);
  return `${formatReadingValue(key === "calories" || value >= 100 ? Math.round(value) : value)} ${NUTRIENT_UNITS[key]}`;
}

/** "Target 100 g", or "Limit 2,300 mg" for a nutrient to stay under. Twin: Android, iOS. */
export function trendTargetLabel(key: keyof Nutrients, target: number, system: NutritionUnits): string {
  return `${LIMIT_KEYS.has(key) ? "Limit" : "Target"} ${nutrientAmount(key, target, system)}`;
}

/** "27 Dec – 2 Jan", with years once the window is long enough for a day and month to repeat. A
 *  custom range already shows its dates, so it gives its length. Twin: Android, iOS. */
export function trendPeriodLabel(start: string, end: string, days: number, custom: boolean): string {
  if (custom) return days === 1 ? "1 day" : `${days} days`;
  const day = (d: string) => days > 300 ? formatDate(d) : formatDate(d, { month: "short", day: "numeric" });
  return `${day(start)} – ${day(end)}`;
}

/** Twin: Android, iOS. */
export function noFoodTitle(days: number, custom: boolean): string {
  return custom ? "No food logged in this period" : `No food logged in these ${days} days`;
}

/** Twin: Android, iOS. */
export const NO_FOOD_TRENDS =
  "Daily calories, protein, carbs and fat appear here once food is logged. For older entries, choose a longer period above.";

/** Twin: Android, iOS. */
export const UNLISTED_NUTRIENT = "None of the food logged in this period lists this nutrient.";

/* ---------------------------------------------------------------------------------------
 * Per-day aggregation for the trends sub-page.
 *
 * Day totals are derived client-side from the diary rather than served by a
 * `/nutrition/daily` endpoint: food entries are Tier-1 encrypted, so day totals are
 * Tier-1-derived math and stay on the client by design. Twins: Android `ui/Nutrients.kt` ↔
 * iOS `UI/Nutrients.swift` for `DayTotal`/`dailyTotals`/`dayWithinTarget`/`consistency` — except `nutritionChartData` below,
 * whose Kotlin counterpart lives in `ui/NutritionTrendsScreen.kt` instead (it needs
 * `NutritionTrendsScreen`'s `MeasurementOut`/chart plumbing, not `Nutrients.kt`'s domain math).
 * ------------------------------------------------------------------------------------- */

/** One calendar day's totals. `logged` distinguishes "ate nothing we know about" from
 *  "logged nothing at all" — the two must never be averaged together. */
export interface DayTotal {
  day: string;
  nutrients: Nutrients;
  logged: boolean;
}

/** Next ISO date. UTC arithmetic so a DST boundary can't skip or repeat a day. */
function nextDay(iso: string): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 1);
  return d.toISOString().slice(0, 10);
}

/**
 * Group diary entries into one row per calendar day across the inclusive range, zero-filling
 * days with nothing logged. Emitted oldest-first.
 */
export function dailyTotals(
  entries: { logged_on: string; nutrients: Nutrients }[],
  start: string,
  end: string,
): DayTotal[] {
  const byDay = new Map<string, Nutrients[]>();
  for (const e of entries) {
    const list = byDay.get(e.logged_on);
    if (list) list.push(e.nutrients);
    else byDay.set(e.logged_on, [e.nutrients]);
  }
  const out: DayTotal[] = [];
  for (let d = start; d <= end; d = nextDay(d)) {
    const rows = byDay.get(d);
    out.push({
      day: d,
      nutrients: rows ? sumNutrients(rows) : emptyNutrients(),
      logged: rows != null,
    });
  }
  return out;
}

/**
 * Did this day land on target for one nutrient? Direction is per-nutrient: calories sit in
 * a band either side, limit keys pass at or under, goal keys pass at or above 90%.
 */
export function dayWithinTarget(
  nutrients: Nutrients,
  targets: NutrientTargets,
  key: keyof Nutrients,
): boolean {
  const target = targets[key];
  if (target == null || target <= 0) return false;
  const value = nutrients[key] ?? 0;
  if (key === "calories") return Math.abs(value - target) <= target * CALORIE_BAND;
  if (LIMIT_KEYS.has(key)) return value <= target * LIMIT_TOLERANCE;
  return value >= target * GOAL_MET_FRACTION;
}

/**
 * Consistency over a window, as TWO figures. Days with nothing logged count toward
 * `totalDays` but never toward `withinTarget`, so "logged 6 of 7 · 4 on target" stays honest
 * in both directions — it neither punishes a missed log nor lets one logged day read 1/1.
 */
export function consistency(
  days: DayTotal[],
  targets: NutrientTargets,
  key: keyof Nutrients,
): { totalDays: number; loggedDays: number; withinTarget: number } {
  let loggedDays = 0;
  let withinTarget = 0;
  for (const d of days) {
    if (!d.logged) continue;
    loggedDays += 1;
    if (dayWithinTarget(d.nutrients, targets, key)) withinTarget += 1;
  }
  return { totalDays: days.length, loggedDays, withinTarget };
}

/**
 * Adapt day totals into the synthetic `Measurement` rows `MeasurementChart` renders, so the
 * trend chart inherits its axis labels, text alternative and offline rendering rather than
 * hand-rolling a fourth chart. Mirrors `sleepChartData` in `@/lib/sleep`.
 *
 * Stamped at `civilNoonIso`, as every chart point that stands for a whole day is. Twin: Android
 * `nutritionChartData` in `ui/NutritionTrendsScreen.kt`.
 *
 * Unlogged days are OMITTED, not zero-filled: `DayTotal.logged` distinguishes "ate
 * nothing we know about" from "logged nothing at all" ("the two must never be averaged
 * together"), so a missing day is a gap between bars rather than a literal 0-kcal day. Protein,
 * carbs and fat are in the family's food units.
 */
export function nutritionChartData(
  days: DayTotal[],
  key: keyof Nutrients,
  memberId: string,
  system: NutritionUnits = "metric",
): Measurement[] {
  return days
    .filter((d) => d.logged)
    .map((d) => ({
      id: `nutrition_${key}_${d.day}`,
      member_id: memberId,
      metric_type: "other" as const,
      custom_metric: `nutrition_${key}`,
      unit: nutrientDisplayUnit(key, system),
      measured_at: civilNoonIso(d.day),
      value: nutrientToDisplay(key, d.nutrients[key] ?? 0, system),
      value2: null,
      notes: null,
      source: "manual" as const,
      source_id: null,
      source_label: null,
    }));
}

/* ---------------------------------------------------------------------------------------
 * Data quality: how a diary row's numbers were arrived at.
 *
 * Twin: Android `ui/Nutrients.kt` ↔ iOS `UI/Nutrients.swift` — same names, same wording, same
 * thresholds. Also consumed by the offline archive viewer, which imports this module
 * directly, so keep it pure (no api client, no providers, no dynamic import).
 * ------------------------------------------------------------------------------------- */

/** Every provenance a logged entry can carry (mirrors backend `FoodEntrySource`). */
export type FoodSource =
  | "manual"
  | "catalog"
  | "barcode"
  | "preset"
  | "text_estimate"
  | "photo_estimate";

/** True when the numbers were ESTIMATED rather than looked up or typed. */
export function isApprox(source?: string | null): boolean {
  return source === "text_estimate" || source === "photo_estimate";
}

/** Short label per provenance, for a chip or a tooltip. */
export const FOOD_SOURCE_LABELS: Record<FoodSource, string> = {
  manual: "Typed in",
  catalog: "From the food catalog",
  barcode: "Barcode scan",
  preset: "Saved meal",
  text_estimate: "Estimated from a description",
  photo_estimate: "Estimated from a photo",
};

/**
 * The chip's full accessible name. Named `foodSourceLabel`, not `sourceLabel`: that name is
 * already taken by MEASUREMENT provenance on Android/iOS (`ui/Metrics.kt`, `UI/Metrics.swift`),
 * and web's twin of that one is `measurementSourceLabel`.
 *
 * `hasPhoto` degrades the wording for a Recents re-log, which inherits `photo_estimate` but
 * not the photo — promising a picture that isn't there would be a small lie on every surface.
 */
export function foodSourceLabel(source?: string | null, hasPhoto = true): string {
  if (source === "photo_estimate" && !hasPhoto) return "Approximate — estimated, re-logged";
  if (source === "photo_estimate") return "Approximate — estimated from a photo";
  if (source === "text_estimate") return "Approximate — estimated from a description";
  return FOOD_SOURCE_LABELS[(source ?? "manual") as FoodSource] ?? "Typed in";
}

/**
 * Open Food Facts publishes under the ODbL, which asks for credit wherever its data is
 * used. Shown under food search and on a picked product, only when an OFF product is
 * actually on screen, so a server that never loaded OFF never claims it. Twin: Android
 * `ui/Nutrients.kt` ↔ iOS `UI/Nutrients.swift` (same names, same copy).
 */
export const OFF_ATTRIBUTION = "Product data from Open Food Facts (ODbL)";
export const OFF_URL = "https://world.openfoodfacts.org";
export const ODBL_URL = "https://opendatacommons.org/licenses/odbl/1-0/";

export function showsOffAttribution(items: readonly { source?: string | null }[]): boolean {
  return items.some((item) => item.source === "off");
}

/**
 * The share of a day's calories that came from an estimate, 0–1.
 *
 * Reading a weekly calorie chart without knowing how much of it was guessed is the gap this
 * closes. Returns 0 for a day with no calories rather than dividing by zero.
 */
export function estimatedShare(
  entries: { nutrients?: { calories?: number } | null; source?: string | null }[],
): number {
  let total = 0;
  let approx = 0;
  for (const e of entries) {
    const calories = e.nutrients?.calories ?? 0;
    total += calories;
    if (isApprox(e.source)) approx += calories;
  }
  return total > 0 ? approx / total : 0;
}

/** Below this, the day-level "some of this is estimated" line is noise — don't show it. */
export const ESTIMATED_SHARE_FLOOR = 0.05;

/** "~40% of these calories are estimated", or "" when there is nothing worth saying. */
export function estimatedShareLine(share: number): string {
  if (share < ESTIMATED_SHARE_FLOOR) return "";
  return `~${Math.round(share * 100)}% of these calories are estimated`;
}

/* NIH/FNB reference assessments, independent of editable DRI/goal targets.
 * Twins: app/services/nutrient_interpretation.py, Android ui/Nutrients.kt, iOS UI/Nutrients.swift.
 * Adult NIH/FNB Tolerable Upper Intake Level literals. Pure: no clock, API or source URL fetch. */
export const UPPER_LIMIT_VERSION = "nih-fnb-adult-ul-2026-10-16-v1";

export type NutrientUpperLimitReference = {
  key: keyof Nutrients;
  amount: number | null;
  unit: string;
  min_age: number;
  max_age: number | null;
  population: "general_adult";
  source: "NIH/FNB";
  source_url: string;
  scope: "all_sources" | "supplements" | "preformed" | "synthetic";
  form: string | null;
  availability: "established" | "not_established" | "form_required";
  version: string;
};

function upperReference(
  key: keyof Nutrients,
  amount: number | null,
  unit: string,
  sourceSuffix: string,
  options: Partial<NutrientUpperLimitReference> = {},
): NutrientUpperLimitReference {
  return {
    key,
    amount,
    unit,
    min_age: 19,
    max_age: null,
    population: "general_adult",
    source: "NIH/FNB",
    source_url: `https://ods.od.nih.gov/factsheets/${sourceSuffix}-HealthProfessional/`,
    scope: "all_sources",
    form: null,
    availability: "established",
    version: UPPER_LIMIT_VERSION,
    ...options,
  };
}

export const NUTRIENT_UPPER_LIMITS: readonly NutrientUpperLimitReference[] = [
  upperReference("vitamin_c_mg", 2000, "mg", "VitaminC"),
  upperReference("vitamin_d_iu", 4000, "IU", "VitaminD"),
  upperReference("iron_mg", 45, "mg", "Iron"),
  upperReference("calcium_mg", 2500, "mg", "Calcium", { max_age: 50 }),
  upperReference("calcium_mg", 2000, "mg", "Calcium", { min_age: 51 }),
  upperReference("zinc_mg", 40, "mg", "Zinc"),
  upperReference("magnesium_mg", 350, "mg", "Magnesium", { scope: "supplements" }),
  upperReference("vitamin_a_ug", null, "µg", "VitaminA", {
    scope: "preformed", form: "preformed vitamin A", availability: "form_required",
  }),
  upperReference("folate_ug", null, "µg", "Folate", {
    scope: "synthetic", form: "synthetic folic acid", availability: "form_required",
  }),
  upperReference("vitamin_b12_ug", null, "µg", "VitaminB12", { availability: "not_established" }),
];

export type UpperLimitStatus = "above" | "within" | "not_established" | "not_assessable";
export type ReferenceContext = {
  as_of: string;
  birth_date: string | null;
  birth_year: number | null;
  population: "general_adult" | "unsupported" | "unknown";
};
export type NutrientAmounts = Partial<Record<keyof Nutrients, number>>;
export type IntakeEvidence = {
  food: NutrientAmounts;
  recorded_supplements: NutrientAmounts;
  planned_supplements: NutrientAmounts;
  unquantified_doses: number;
  complete: boolean;
  planned_complete: boolean;
};
export type UpperLimitAssessment = {
  status: UpperLimitStatus;
  amount: number | null;
  reference: NutrientUpperLimitReference | null;
  basis: "recorded" | "planned" | "food_only";
  reason:
    | "above" | "within" | "no_reference" | "form_unknown"
    | "person_unknown" | "intake_incomplete" | "source_scope_missing";
};

function referenceDate(value: string | null): Date | null {
  if (!value || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(value) || value.startsWith("0000")) {
    return null;
  }
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value ? date : null;
}

/** Resolves age only, so a supported age can enable the explicit population choice. */
export function ageBand(context: ReferenceContext): "19_50" | "51_plus" | null {
  const asOf = referenceDate(context.as_of);
  if (!asOf) return null;
  let lower: number;
  let upper: number;
  if (context.birth_date != null) {
    const born = referenceDate(context.birth_date);
    if (!born || born > asOf) return null;
    lower = upper = asOf.getUTCFullYear() - born.getUTCFullYear() -
      (context.as_of.slice(5) < context.birth_date.slice(5) ? 1 : 0);
  } else {
    const year = context.birth_year;
    if (year == null || !Number.isInteger(year) || year < 1 || year > asOf.getUTCFullYear()) {
      return null;
    }
    upper = asOf.getUTCFullYear() - year;
    lower = upper - 1;
  }
  if (lower >= 19 && upper <= 50) return "19_50";
  return lower >= 51 ? "51_plus" : null;
}

/** No goal input: editing a personal target cannot raise this reference ceiling. */
export function nutrientUpperLimit(
  key: keyof Nutrients,
  context: ReferenceContext,
  evidence: IntakeEvidence,
  basis: UpperLimitAssessment["basis"],
  references: readonly NutrientUpperLimitReference[] = NUTRIENT_UPPER_LIMITS,
): UpperLimitAssessment {
  const band = ageBand(context);
  const reference = references.find((r) =>
    r.key === key && r.population === "general_adult" && band != null &&
    r.min_age <= (band === "19_50" ? 19 : 51) &&
    (r.max_age == null || (band === "19_50" && r.max_age >= 50)),
  ) ?? null;
  const supplemental = reference?.scope === "supplements";
  const sources = supplemental ? [] : [evidence.food];
  if (basis !== "food_only") {
    sources.push(basis === "planned" ? evidence.planned_supplements : evidence.recorded_supplements);
  }
  const values = sources.map((s) => s[key] ?? 0);
  const valid = (v: number) => Number.isFinite(v) && v >= 0;
  const total = values.filter((v) => valid(v) && v > 0).reduce((a, b) => a + b, 0);
  const amount = total > 0 && Number.isFinite(total) ? total : null;
  const result = (
    status: UpperLimitStatus,
    reason: UpperLimitAssessment["reason"],
  ): UpperLimitAssessment => ({ status, amount, reference, basis, reason });
  if (!band || context.population !== "general_adult") {
    return result("not_assessable", "person_unknown");
  }
  if (!reference || reference.availability === "not_established") {
    return result("not_established", "no_reference");
  }
  if (reference.availability === "form_required") return result("not_assessable", "form_unknown");
  if (supplemental && basis === "food_only") return result("not_assessable", "source_scope_missing");
  if (amount != null && reference.amount != null && amount > reference.amount) {
    return result("above", "above");
  }
  const complete = basis === "planned" ? evidence.planned_complete : evidence.complete;
  if (amount == null || !values.every(valid) || !complete ||
      (basis === "recorded" && evidence.unquantified_doses > 0)) {
    return result("not_assessable", "intake_incomplete");
  }
  return result("within", "within");
}

/* Recorded doses, planned doses and food, kept apart at full precision.
 * Twins: Android ui/Nutrients.kt `nutrientIntake`/`nutrientDoseRatio` (day projection:
 * data/offline/IntakeCoverage.kt `intakeEvidenceDay`), iOS UI/Nutrients.swift (projection:
 * Data/Offline/IntakeCoverage.swift). Vectors: dose_cases/day_cases in
 * tests/fixtures/nutrient_interpretation.json. Planned counts come only from `plannedDoses`. */
export type FoodEvidence = {
  member_id: string;
  logged_on: string;
  nutrients: Partial<Record<string, number | null>>;
};
export type SupplementEvidence = {
  id: string;
  member_id: string;
  active: boolean;
  frequency: string;
  schedule?: DoseSchedule | null;
  started_on: string | null;
  ended_on: string | null;
  spans?: { started_on: string; ended_on: string | null }[] | null;
  dose: number | null;
  dose_unit: string | null;
  nutrients: Record<string, number>;
  reminder_times?: string[];
};
/** An acknowledged server/vault intake row. `status` is optional: missing means taken. */
export type IntakeEvidenceRow = {
  id: string;
  supplement_id: string;
  member_id: string;
  taken_on: string;
  taken_at?: string | null;
  dose?: string | null;
  status?: string | null;
};

const DOSE_OVERRIDE = /^[\t\n\x0B\f\r ]*([0-9]+(?:[.,][0-9]+)?)[\t\n\x0B\f\r ]+([^\t\n\x0B\f\r ]+)[\t\n\x0B\f\r ]*$/;
const MASS_TO_UG: Record<string, number> = {
  g: 1_000_000, mg: 1_000, ug: 1, "\u00b5g": 1, "\u03bcg": 1, mcg: 1,
};

/** How many usual doses a recorded override is: 1 without an override; null unless the whole
 *  string is a positive plain decimal and one unit that matches the usual unit exactly or on
 *  the mass ladder. No IU↔mass, mL↔mg, fraction, range, word or plural inference. */
export function nutrientDoseRatio(override: string | null, dose: number | null,
  doseUnit: string | null): number | null {
  if (override == null) return 1;
  const match = DOSE_OVERRIDE.exec(override);
  const value = match ? parseNumber(match[1]) : null;
  if (!match || value == null || !(value > 0) || dose == null || !Number.isFinite(dose) ||
      !(dose > 0) || doseUnit == null) return null;
  const unit = match[2].toLowerCase();
  const usual = doseUnit.trim().toLowerCase();
  let ratio: number | null = null;
  if (unit === usual) ratio = value / dose;
  else if (unit in MASS_TO_UG && usual in MASS_TO_UG) {
    ratio = (value * MASS_TO_UG[unit]) / (dose * MASS_TO_UG[usual]);
  }
  return ratio != null && Number.isFinite(ratio) && ratio > 0 ? ratio : null;
}

const INSTANT = /^([0-9]{4}-[0-9]{2}-[0-9]{2})T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,9})?(?:Z|[+-](?:0[0-9]|1[0-4]):[0-5][0-9])$/;

/** The account day an intake belongs to: a timestamp projected into `zone`, else the unchanged
 *  civil `taken_on`; null for an invalid timestamp, zone or date — never a device-zone guess. */
export function intakeEvidenceDay(takenOn: string, takenAt: string | null | undefined,
  zone: string): string | null {
  if (takenAt != null) {
    const match = INSTANT.exec(takenAt);
    if (!match || !referenceDate(match[1]) || validZone(zone) == null) return null;
    return isoDateInZone(takenAt, zone);
  }
  return referenceDate(takenOn) ? takenOn : null;
}

/** Declared label amounts: known keys with a finite positive amount. */
function labelAmounts(nutrients: Record<string, number | null | undefined>): NutrientAmounts {
  const out: NutrientAmounts = {};
  for (const key of ALL_NUTRIENT_KEYS) {
    const value = nutrients[key];
    if (typeof value === "number" && Number.isFinite(value) && value > 0) out[key] = value;
  }
  return out;
}

function addAmounts(into: NutrientAmounts, amounts: NutrientAmounts, times: number): void {
  for (const key of ALL_NUTRIENT_KEYS) {
    const value = amounts[key];
    if (value != null) into[key] = (into[key] ?? 0) + value * times;
  }
}

/** One person's selected day: food, recorded doses and planned doses, never added together.
 *  Unrounded. A skipped row counts nothing; an unknown status, invalid day or failed read
 *  leaves the evidence incomplete; a taken row that can't be quantified counts once. */
export function nutrientIntake(day: string, zone: string, foods: FoodEvidence[],
  supplements: SupplementEvidence[], intakes: IntakeEvidenceRow[], complete: boolean): IntakeEvidence {
  const zoneOk = validZone(zone) != null;
  const out: IntakeEvidence = {
    food: {}, recorded_supplements: {}, planned_supplements: {}, unquantified_doses: 0,
    complete: complete && zoneOk, planned_complete: complete && zoneOk,
  };
  for (const food of foods) {
    if (food.logged_on !== day) continue;
    for (const key of ALL_NUTRIENT_KEYS) {
      const value = food.nutrients[key];
      if (value == null || value === 0) continue;
      if (!Number.isFinite(value) || value < 0) {
        out.complete = false;
        out.planned_complete = false;
        continue;
      }
      out.food[key] = (out.food[key] ?? 0) + value;
    }
  }
  for (const row of intakes) {
    const status = row.status ?? "taken";
    if (status === "skipped") continue;
    const rowDay = status === "taken" ? intakeEvidenceDay(row.taken_on, row.taken_at, zone) : null;
    if (rowDay == null) {
      out.complete = false;
      continue;
    }
    if (rowDay !== day) continue;
    const supplement = supplements.find((s) => s.id === row.supplement_id);
    const label = supplement && supplement.member_id === row.member_id
      ? labelAmounts(supplement.nutrients) : {};
    const ratio = supplement ? nutrientDoseRatio(row.dose ?? null, supplement.dose, supplement.dose_unit) : null;
    if (ratio == null || Object.keys(label).length === 0) {
      out.unquantified_doses += 1;
      continue;
    }
    addAmounts(out.recorded_supplements, label, ratio);
  }
  if (!zoneOk) return out;
  for (const supplement of supplements) {
    if (scheduleOf(supplement, day).pattern === "as_needed") continue;
    const count = plannedDoses(supplement, day, zone);
    if (count == null) {
      out.planned_complete = false;
      continue;
    }
    if (count === 0) continue;
    const label = labelAmounts(supplement.nutrients);
    if (Object.keys(label).length === 0) out.planned_complete = false;
    // One label dose per planned occurrence, added (not multiplied) identically on every twin.
    else for (let i = 0; i < count; i += 1) addAmounts(out.planned_supplements, label, 1);
  }
  return out;
}

/* The shared copy and the per-key assessment map behind every nutrient card.
 * Twins: Android ui/Nutrients.kt, iOS UI/Nutrients.swift (same names and strings). */
export const NUTRIENT_COPY = {
  recorded: "Recorded intake",
  planned: "Planned supplements — not recorded as taken",
  recordedEstimate: "Estimated from recorded doses and current label",
  incompleteDoses: "Some recorded doses could not be quantified.",
  incompleteRead: "Some of this day's records could not be loaded, so no upper limit is shown as met.",
  above: "Above the reference upper limit — check the amount and discuss it with your clinician. This does not establish toxicity.",
  plannedAbove: "The planned amount exceeds the reference upper limit; it has not been recorded as taken.",
  formRequired: "Upper limit needs the nutrient form from the label",
  b12: "No upper limit established; a higher percentage is not a benefit score.",
  noReference: "No upper limit in this reference dataset",
  supplementsOnly: "This upper limit covers supplement intake only; food is not compared with it.",
  personUnknown: "Upper limit not assessed for this person",
  microMet: "Reference intake reached",
  within: "Recorded amount at or below this reference upper limit",
  unlinked: "Unlinked dose logs do not include nutrient composition.",
  referenceTitle: "Upper-limit reference",
  notAssessedChoice: "Not assessed for this person",
  adultChoice: "Compare with general adult (19+) reference",
  adultCompared: "Compared with the general adult (19+) reference.",
  adultUnavailable: "An adult comparison needs a known adult age.",
  // Report, hub and viewer outputs are recorded FOOD only.
  foodOnlyScope: "Recorded intake · Food only",
  supplementsExcluded: "Supplement intake is not included in this view.",
  plannedRegimen: "Planned regimen — not recorded as taken",
  // The offline viewer's archive-frozen reference.
  referenceUnavailable: "Upper-limit reference unavailable in this archive",
  chooseOnePerson: "Choose one person to compare reference intakes.",
} as const;

/** One assessment per micronutrient on `basis`, for one person's evidence. No goal input. */
export function upperLimitAssessments(
  context: ReferenceContext,
  evidence: IntakeEvidence,
  basis: UpperLimitAssessment["basis"],
  references: readonly NutrientUpperLimitReference[] = NUTRIENT_UPPER_LIMITS,
): Partial<Record<keyof Nutrients, UpperLimitAssessment>> {
  const out: Partial<Record<keyof Nutrients, UpperLimitAssessment>> = {};
  for (const key of MICRONUTRIENT_KEYS) {
    out[key] = nutrientUpperLimit(key, context, evidence, basis, references);
  }
  return out;
}

/** The per-nutrient line an assessment shows, or null when it adds nothing to the card's one
 *  population line (person_unknown and intake_incomplete are stated once, not per nutrient). */
export function upperLimitMessage(assessment: UpperLimitAssessment | undefined): string | null {
  if (!assessment) return null;
  switch (assessment.reason) {
    case "above":
      return assessment.basis === "planned" ? NUTRIENT_COPY.plannedAbove : NUTRIENT_COPY.above;
    case "within": {
      const r = assessment.reference!;
      const band = r.max_age == null ? `${r.min_age}+` : `${r.min_age}–${r.max_age}`;
      const scope = r.scope === "supplements" ? "supplements only" : "all sources";
      return `${NUTRIENT_COPY.within} (general adult ${band}, ${r.source}, ${scope}).`;
    }
    case "form_unknown":
      return NUTRIENT_COPY.formRequired;
    case "no_reference":
      return assessment.reference ? NUTRIENT_COPY.b12 : NUTRIENT_COPY.noReference;
    case "source_scope_missing":
      return NUTRIENT_COPY.supplementsOnly;
    default:
      return null;
  }
}
