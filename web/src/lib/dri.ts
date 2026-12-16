import type { NutritionGoal, Nutrients } from "@/lib/types";

/**
 * Daily Reference Intake (DRI) presets — adult reference values per nutrient. These are
 * general guidance values (not personalised clinical advice); pick a preset by region and
 * override per person. US = FDA Daily Values; EU = NRVs (Reg 1169/2011); WHO ≈ WHO/FAO
 * adult references. Android twin: `ui/Nutrients.kt` — keep the values in sync.
 */
export type DriPreset = "us" | "eu" | "who";

export const DRI_PRESETS: { value: DriPreset; label: string }[] = [
  { value: "us", label: "US (FDA Daily Values)" },
  { value: "eu", label: "EU (NRVs)" },
  { value: "who", label: "WHO / FAO" },
];

type Targets = Partial<Record<keyof Nutrients, number>>;

const US: Targets = {
  calories: 2000,
  protein_g: 50,
  carbs_g: 275,
  fat_g: 78,
  saturated_fat_g: 20,
  fiber_g: 28,
  sugar_g: 50,
  sodium_mg: 2300,
  cholesterol_mg: 300,
  potassium_mg: 4700,
  vitamin_a_ug: 900,
  vitamin_c_mg: 90,
  vitamin_d_iu: 800,
  vitamin_b12_ug: 2.4,
  folate_ug: 400,
  iron_mg: 18,
  calcium_mg: 1300,
  magnesium_mg: 420,
  zinc_mg: 11,
};

const EU: Targets = {
  calories: 2000,
  protein_g: 50,
  carbs_g: 260,
  fat_g: 70,
  saturated_fat_g: 20,
  fiber_g: 25,
  sugar_g: 90,
  sodium_mg: 2400,
  cholesterol_mg: 300,
  potassium_mg: 2000,
  vitamin_a_ug: 800,
  vitamin_c_mg: 80,
  vitamin_d_iu: 200,
  vitamin_b12_ug: 2.5,
  folate_ug: 200,
  iron_mg: 14,
  calcium_mg: 800,
  magnesium_mg: 375,
  zinc_mg: 10,
};

const WHO: Targets = {
  calories: 2000,
  protein_g: 50,
  carbs_g: 260,
  fat_g: 70,
  saturated_fat_g: 22,
  fiber_g: 25,
  sugar_g: 50,
  sodium_mg: 2000,
  cholesterol_mg: 300,
  potassium_mg: 3510,
  vitamin_a_ug: 600,
  vitamin_c_mg: 45,
  vitamin_d_iu: 600,
  vitamin_b12_ug: 2.4,
  folate_ug: 400,
  iron_mg: 14,
  calcium_mg: 1000,
  magnesium_mg: 260,
  zinc_mg: 10,
};

const PRESETS: Record<DriPreset, Targets> = { us: US, eu: EU, who: WHO };

const EU_COUNTRIES = new Set([
  "GB", "IE", "FR", "DE", "ES", "IT", "PT", "NL", "BE", "LU", "AT", "DK", "SE",
  "FI", "NO", "PL", "CZ", "SK", "HU", "RO", "BG", "GR", "HR", "SI", "EE", "LV",
  "LT", "CY", "MT",
]);

/** Default preset for a self-declared ISO country (US/CA → us, EU/UK → eu, else WHO). */
export function presetForCountry(country?: string | null): DriPreset {
  const c = (country ?? "").toUpperCase();
  if (c === "US" || c === "CA") return "us";
  if (EU_COUNTRIES.has(c)) return "eu";
  return "who";
}

/** The preset a goal uses: its explicit `dri_preset`, else derived from the country. */
export function resolvePreset(goal: NutritionGoal | undefined, country?: string | null): DriPreset {
  const p = goal?.dri_preset;
  if (p === "us" || p === "eu" || p === "who") return p;
  return presetForCountry(country);
}

/**
 * Effective per-nutrient daily targets: the preset values, with the goal's macro targets
 * (calories/protein/carbs/fat) and any per-nutrient overrides applied on top.
 */
export function effectiveTargets(
  goal: NutritionGoal | undefined,
  country?: string | null,
): Targets {
  const base: Targets = { ...PRESETS[resolvePreset(goal, country)] };
  if (goal) {
    base.calories = goal.calorie_target;
    base.protein_g = goal.protein_g;
    base.carbs_g = goal.carbs_g;
    base.fat_g = goal.fat_g;
  }
  for (const [k, v] of Object.entries(goal?.nutrient_targets ?? {})) {
    base[k as keyof Nutrients] = v as number;
  }
  return base;
}

/** Preset value for a single nutrient (for the per-person edit prefill). */
export function presetValue(preset: DriPreset, key: keyof Nutrients): number | undefined {
  return PRESETS[preset][key];
}
