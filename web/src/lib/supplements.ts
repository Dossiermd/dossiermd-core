import {
  adherenceAvailability,
  describeSchedule,
  expectedDoses,
  scheduleOf,
  slotsCarryWhen,
  todayIn,
  type AdherenceAvailability,
  type DoseSchedule,
} from "@/lib/doseSchedule";
import { addDaysIso, formatClock, parseNumber } from "@/lib/utils";
import type { Nutrients, Supplement, SupplementFrequency } from "@/lib/types";

export const FREQUENCY_LABELS: Record<SupplementFrequency, string> = {
  daily: "Daily",
  twice_daily: "Twice daily",
  thrice_daily: "3× daily",
  weekly: "Weekly",
  as_needed: "As needed",
  // Derived by the server for any schedule richer than the five above.
  custom: "Custom schedule",
};

/** Labels for the legacy `timing` time-of-day value (the old "When" dropdown — dose labels in
 *  the schedule replaced it; a stored value is still displayed). `value` is the empty string for
 *  the unset ("Any time") option; everything else is the lowercase label verbatim. */
export const SUPPLEMENT_TIMES_OF_DAY: { value: string; label: string }[] = [
  { value: "", label: "Any time" },
  { value: "morning", label: "Morning" },
  { value: "noon", label: "Noon" },
  { value: "afternoon", label: "Afternoon" },
  { value: "evening", label: "Evening" },
  { value: "night", label: "Night" },
  { value: "bedtime", label: "Bedtime" },
];

/** Food-relationship ("intake timing") choices — how a dose relates to meals. This is
 *  the canonical map shared by supplements and medication records. The empty string is
 *  the "no preference" / unset option (stored as null). The non-empty values mirror the
 *  backend's `intake_timing` enum verbatim. */
export const INTAKE_TIMINGS: { value: string; label: string }[] = [
  { value: "", label: "No preference" },
  { value: "with_food", label: "With food" },
  { value: "empty_stomach", label: "On an empty stomach" },
  { value: "before_food", label: "Before food" },
  { value: "after_food", label: "After food" },
  { value: "with_water", label: "With water" },
];

const INTAKE_TIMING_LABELS: Record<string, string> = {
  no_preference: "No preference",
  with_food: "With food",
  empty_stomach: "On an empty stomach",
  before_food: "Before food",
  after_food: "After food",
  with_water: "With water",
};

/** Human label for a stored `intake_timing` value, or "" for unset / "no_preference"
 *  (which we treat as "no badge worth showing"). Unknown values fall back to themselves. */
export function intakeTimingLabel(value: string | null | undefined): string {
  if (!value || value === "no_preference") return "";
  return INTAKE_TIMING_LABELS[value] ?? value;
}

/** The Medications page's line to Treatment cycles, shown only while `treatments` is on. It
 *  settles which page a repeating course belongs on; regular doses stay in Medications.
 *  TWIN: Android `ui/SupplementsScreen.kt`, iOS `Screens/SupplementsScreen.swift`. */
export const TREATMENT_CYCLES_POINTER =
  "On a repeating course of chemo, biologics or infusions? Track it in Treatment cycles.";

/**
 * What every surface says instead of a percentage when a regimen that DOES have a schedule
 * has no adherence figure — the server declined to compute one because the regimen has not
 * been active long enough for the ratio to mean anything (`compute_adherence`'s
 * `_MIN_ACTIVE_DAYS` / `_MIN_EXPECTED_DOSES`; a medication added two minutes ago used to
 * report "100% (30d)" off a denominator of one dose, and its mirror 0% raised "is being
 * missed more often than not" to a carer on day one).
 *
 * `null` therefore means two different things and they must not be collapsed: `as_needed`
 * is "As needed", a null on a scheduled regimen is this. One vocabulary across web, the
 * archive viewer and the native clients.
 *
 * The sentence now says WHY, from the schedule-aware
 * `AdherenceAvailability` (`@/lib/doseSchedule`). `null` when a figure is available, for as
 * needed, and with no availability at all. A frozen archive passes its own `archiveWindow`
 * (active days + expected doses it covers) and never promises a future date.
 *
 * TWIN: Android `ui/SupplementsScreen.kt` `ADHERENCE_NO_HISTORY`,
 * iOS `Screens/SupplementsScreen.swift` `ADHERENCE_NO_HISTORY`.
 */
export function ADHERENCE_NO_HISTORY(
  availability: AvailabilityLike | null | undefined,
  archiveWindow?: { days: number; expected: number },
): string | null {
  if (!availability || availability.status === "available") return null;
  if (availability.status === "start_unknown") return "Add a start date to show adherence.";
  if (archiveWindow) {
    return `Not enough history at export — this archive covers ${archiveWindow.days} days and ${archiveWindow.expected} expected doses.`;
  }
  if (availability.status === "waiting" && availability.minimum_days != null) {
    return `Not enough history yet — adherence appears after ${availability.minimum_days} days`;
  }
  return "Not enough history yet — fewer than 3 doses are expected in this scoring period.";
}

/** The generated contract's availability shape (all fields optional) or the narrowed one. */
export type AvailabilityLike =
  | AdherenceAvailability
  | { status: string; minimum_days?: number | null; available_on?: string | null };

/** The short pill a live regimen list shows for a scheduled item with no figure yet; its full
 *  `ADHERENCE_NO_HISTORY` sentence sits once in the list's explanation region and describes it.
 *  TWIN: Android/iOS `ADHERENCE_BUILDING`. */
export const ADHERENCE_BUILDING = "Building history";

/** Why a live, scheduled regimen has no adherence figure, or null when it has one (or is as
 *  needed, or the server says a figure is available but did not send one — the plain
 *  `ADHERENCE_BUILDING` state, never an invented prediction). Reads the server's
 *  `adherence_availability`; a response cached before it existed is worked out locally over
 *  the same 30-day window. TWIN: Android/iOS `regimenHistoryMessage`. */
export function regimenHistoryMessage(
  s: {
    frequency: string;
    schedule?: DoseSchedule | null;
    started_on: string | null;
    ended_on?: string | null;
    reminder_times?: string[];
    adherence_30d?: number | null;
    adherence_availability?: AvailabilityLike | null;
  },
  todayIso: string,
  now: Date = new Date(),
): string | null {
  const schedule = scheduleOf(s, todayIso);
  if (schedule.pattern === "as_needed" || s.adherence_30d != null) return null;
  // The fallback scores on the schedule's OWN day, as the server's `schedule_today` does.
  const day = schedule.tz ? todayIn(schedule.tz, now) : todayIso;
  const availability = s.adherence_availability !== undefined
    ? s.adherence_availability
    : adherenceAvailability(schedule, s.started_on, s.ended_on ?? null, day, addDaysIso(day, -29));
  return ADHERENCE_NO_HISTORY(availability);
}

/**
 * Minimum history before a doses-logged/doses-expected ratio is reported at all. Mirrors
 * `app/services/supplement.py` `_MIN_ACTIVE_DAYS` / `_MIN_EXPECTED_DOSES`, for the one
 * client that re-derives adherence rather than reading the server's field: the offline
 * archive viewer, which has no live clock. "Expected doses" is the schedule's own
 * `Σ expectedDoses(day)` (`@/lib/doseSchedule`) over the active days. Without them an archive
 * covering three days would show 100% where the live app says it cannot tell.
 *
 * TWIN: `app/services/supplement.py` `_MIN_ACTIVE_DAYS` / `_MIN_EXPECTED_DOSES`.
 */
export const ADHERENCE_MIN_ACTIVE_DAYS = 3;
export const ADHERENCE_MIN_EXPECTED_DOSES = 3;

/** Sanitise a user-provided URL before it goes into an `<a href>`.
 *  `source_url` is free text; React does NOT sanitise href, so a stored
 *  `javascript:`/`data:` value would execute on click (stored XSS in a
 *  multi-login family). Allow only absolute http(s) URLs; anything else
 *  (relative, javascript:, data:, mailto:, blank) returns null → render no link. */
export function safeHttpUrl(u: string | null | undefined): string | null {
  if (!u) return null;
  const t = u.trim();
  return /^https?:\/\//i.test(t) ? t : null;
}

/** Common dose units for the supplement/medication picker — a constrained dropdown rather than
 *  a free-text field (with a "custom" escape for the rare unlisted unit). Twin: Android
 *  `ui/SupplementsScreen.kt` `DOSE_UNITS`. */
export const DOSE_UNITS = [
  "mg",
  "mcg",
  "g",
  "IU",
  "mL",
  "drops",
  "spray",
  "puff",
  "tablet",
  "capsule",
  "gummy",
  "sachet",
  "unit",
  "%",
];

/** A dose chip's text: its time plus the dose actually taken when it differed.
 *  ↔ Android ui/SupplementsScreen.kt doseChipLabel ↔ iOS Screens/SupplementsScreen.swift doseChipLabel */
export function doseChipLabel(time: string, dose: string | null | undefined, skipped = false): string {
  if (skipped) return time === "logged" ? "Skipped" : `Skipped · ${time}`;
  const d = dose?.trim();
  return d ? `${time} · ${d}` : time;
}

/** Accessible name for undoing one dose.
 *  ↔ Android ui/SupplementsScreen.kt removeDoseLabel ↔ iOS Screens/SupplementsScreen.swift removeDoseLabel */
export function removeDoseLabel(time: string, skipped = false): string {
  return `Remove dose ${skipped ? "skipped" : "logged"} ${time === "logged" ? "earlier" : time}`;
}

/** A supplement's dose + unit as a single label ("1000 mg"), or empty when unknown. */
export function doseLabel(dose: number | string | null, unit: string | null): string {
  if (dose == null && !unit) return "";
  return [dose ?? "", unit ?? ""].filter((x) => x !== "").join(" ").trim();
}

/** The line under a regimen's name on its Medications / Supplements page row: dose · schedule ·
 *  the pre-schedule time of day · intake timing. Shared by that row, the person-page card, the
 *  reminder dialog and the Inbox's medication picker, so they never drift. Android/iOS
 *  `supplementSummary` is their own row's line (it adds course, class and brand), so this is
 *  not a twin. */
export function supplementSummary(s: Supplement, today: string): string {
  const schedule = scheduleOf(s, today);
  // A pre-schedule time of day ("morning") shows only while no dose says when itself.
  const legacyTiming = slotsCarryWhen(schedule) ? null : s.timing;
  return [
    doseLabel(s.dose, s.dose_unit),
    describeSchedule(schedule, formatClock),
    legacyTiming
      ? (SUPPLEMENT_TIMES_OF_DAY.find((t) => t.value === legacyTiming)?.label ?? legacyTiming)
      : "",
    intakeTimingLabel(s.intake_timing),
  ]
    .filter(Boolean)
    .join(" · ");
}

// --- ingredient class (structured facet) -----------------------------------
// A lightweight structured class so a non-micronutrient (Nattokinase → enzyme, fish oil →
// fatty_acid) isn't just free text. Same vocabulary as the backend `SUPPLEMENT_CLASSES` and
// the catalog's `category`. `classifySupplement` is a TWIN of backend
// `app/services/supplement_classify.py classify_supplement` (and Android `ui/SupplementsScreen.kt`
// `classifySupplement`) — keep the ordered rules + `-ase` fallback byte-for-byte in sync.
export const SUPPLEMENT_CLASSES = [
  "vitamin",
  "mineral",
  "botanical",
  "enzyme",
  "probiotic",
  "amino_acid",
  "fatty_acid",
  "protein",
  "other",
] as const;
export type SupplementClass = (typeof SUPPLEMENT_CLASSES)[number];

export const SUPPLEMENT_CLASS_LABELS: Record<string, string> = {
  vitamin: "Vitamin",
  mineral: "Mineral",
  botanical: "Botanical / herb",
  enzyme: "Enzyme",
  probiotic: "Probiotic",
  amino_acid: "Amino acid",
  fatty_acid: "Fatty acid",
  protein: "Protein",
  other: "Other",
};

/** ↔ backend schemas ↔ Android/iOS SupplementsScreen; viewer imports this map. */
export const MEDICATION_CLASS_LABELS: Record<string, string> = {
  analgesic: "Pain relief",
  nsaid: "Anti-inflammatory medicine",
  antiplatelet: "Antiplatelet",
  antibiotic: "Antibiotic",
  ace_inhibitor: "ACE inhibitor",
  arb: "Angiotensin receptor blocker",
  calcium_channel_blocker: "Calcium channel blocker",
  beta_blocker: "Beta blocker",
  statin: "Statin",
  antidiabetic: "Diabetes medicine",
  insulin: "Insulin",
  thyroid: "Thyroid medicine",
  ppi: "Proton pump inhibitor",
  h2_antagonist: "H2 blocker",
  bronchodilator: "Bronchodilator",
  corticosteroid: "Corticosteroid",
  leukotriene_antagonist: "Leukotriene blocker",
  antihistamine: "Antihistamine",
  ssri: "SSRI antidepressant",
  antidepressant: "Antidepressant",
  anticonvulsant: "Anticonvulsant",
  benzodiazepine: "Benzodiazepine",
  anticoagulant: "Anticoagulant",
  diuretic: "Diuretic",
  supplement_rx: "Prescribed vitamin or mineral",
  other: "Other medicine",
};

/** Human labels only: legacy and future codes remain stored unchanged. */
export function regimenClassLabel(kind: string | undefined, value: string | null | undefined): string {
  const labels = kind === "medication" ? MEDICATION_CLASS_LABELS : SUPPLEMENT_CLASS_LABELS;
  return (value && Object.prototype.hasOwnProperty.call(labels, value) ? labels[value] : null)
    ?? (kind === "medication" ? "Other medicine" : "Other supplement");
}

/** Supplement-compatible wrapper. */
export function supplementClassLabel(value: string | null | undefined): string {
  return regimenClassLabel("supplement", value);
}

/** ↔ Android/iOS regimenVocabulary. Exact patient and accessibility copy. */
export function regimenVocabulary(kind: string | undefined) {
  const noun = kind === "medication" ? "medication" : "supplement";
  const title = kind === "medication" ? "Medication" : "Supplement";
  return {
    add: `Add ${noun}`,
    added: `${title} added`,
    actions: `${title} actions`,
    reminder: `${title} reminder`,
    stop: "Stop taking",
    start: "Start taking again",
    stopped: "Stopped taking",
    deleteDescription: `This removes the ${noun} and its dose history.`,
    keepTaking: "Keep taking",
    stopConfirmation: (name: string) => `Stop taking ${name}? Reminders will stop. Your dose history will be kept.`,
  };
}

// Ordered (class, keywords) rules — FIRST MATCH WINS; order matters (protein before amino_acid
// so collagen/whey aren't amino acids; fatty_acid before botanical so "flaxseed oil" is a fat).
const CLASS_KEYWORDS: [SupplementClass, string[]][] = [
  ["enzyme", ["nattokinase", "serrapeptase", "serratiopeptidase", "lumbrokinase", "bromelain",
    "papain", "lipase", "protease", "amylase", "lactase", "digestive enzyme", "enzyme"]],
  ["probiotic", ["probiotic", "lactobacillus", "bifidobacter", "acidophilus", "saccharomyces", "cfu"]],
  ["fatty_acid", ["omega", "fish oil", "krill", "cod liver", "epa", "dha", "flax oil",
    "flaxseed oil", "evening primrose", "mct", "fatty acid"]],
  ["protein", ["whey", "casein", "collagen", "protein"]],
  ["vitamin", ["vitamin", "multivitamin", "folate", "folic", "biotin", "niacin", "thiamin",
    "riboflavin", "cobalamin", "ascorbic", "tocopherol", "retinol"]],
  ["mineral", ["magnesium", "zinc", "iron", "calcium", "potassium", "selenium", "iodine",
    "copper", "manganese", "chromium", "molybdenum", "phosphorus", "boron"]],
  ["amino_acid", ["amino", "creatine", "glutamine", "taurine", "carnitine", "arginine",
    "citrulline", "lysine", "glycine", "tyrosine", "tryptophan", "theanine", "beta-alanine",
    "cysteine", "nac ", "n-acetyl"]],
  ["botanical", ["extract", "root", "leaf", "bark", "herb", "botanical", "turmeric", "curcumin",
    "ashwagandha", "ginkgo", "garlic", "ginseng", "echinacea", "milk thistle", "rhodiola",
    "ginger", "green tea", "saw palmetto", "valerian", "elderberry", "berberine", "maca"]],
];

/** Best-effort ingredient class from a supplement name (one of SUPPLEMENT_CLASSES), used to
 *  pre-fill the class field in the add dialog. Falls back to "other". Mirrors the backend. */
export function classifySupplement(name: string | null | undefined): SupplementClass {
  const n = (name ?? "").toLowerCase();
  if (!n.trim()) return "other";
  for (const [cls, keywords] of CLASS_KEYWORDS) {
    if (keywords.some((kw) => n.includes(kw))) return cls;
  }
  // A trailing "-ase" token (an enzyme) not caught by the explicit list above.
  if (n.replace(/-/g, " ").split(/\s+/).some((tok) => tok.length > 4 && tok.endsWith("ase")))
    return "enzyme";
  return "other";
}

// --- single-ingredient nutrient recognition --------------------------------
// Twins: Android ui/SupplementsScreen.kt ↔ iOS Screens/SupplementDialogs.swift; backend
// `app/services/supplement.py derive_supplement_nutrients`: recognise a
// single-nutrient supplement (Vitamin C, Iron, …) from its name + dose so it counts toward the
// nutrition micronutrient view without manual nutrient entry. Keep the alias list + unit
// conversions in sync with the backend. Used for a LIVE HINT in the add/edit dialog; the backend
// is authoritative (it derives the same way when a supplement has no explicit `nutrients`).
const NUTRIENT_ALIASES: [string, keyof Nutrients][] = [
  ["vitamin b12", "vitamin_b12_ug"],
  ["cobalamin", "vitamin_b12_ug"],
  ["vitamin d3", "vitamin_d_iu"],
  ["vitamin d2", "vitamin_d_iu"],
  ["vitamin d", "vitamin_d_iu"],
  ["cholecalciferol", "vitamin_d_iu"],
  ["vitamin c", "vitamin_c_mg"],
  ["ascorbic acid", "vitamin_c_mg"],
  ["vitamin a", "vitamin_a_ug"],
  ["folate", "folate_ug"],
  ["folic acid", "folate_ug"],
  ["iron", "iron_mg"],
  ["calcium", "calcium_mg"],
  ["magnesium", "magnesium_mg"],
  ["zinc", "zinc_mg"],
  ["potassium", "potassium_mg"],
  ["sodium", "sodium_mg"],
  ["fibre", "fiber_g"],
  ["fiber", "fiber_g"],
  ["protein", "protein_g"],
];

const MASS_UG: Record<string, number> = { g: 1_000_000, mg: 1000, mcg: 1 };

function normDoseUnit(unit: string | null | undefined): string {
  const u = (unit ?? "").trim().toLowerCase();
  if (["mcg", "µg", "ug", "microgram", "micrograms"].includes(u)) return "mcg";
  if (["mg", "milligram", "milligrams"].includes(u)) return "mg";
  if (["g", "gram", "grams", "gm"].includes(u)) return "g";
  if (["iu", "i.u.", "iu.", "international unit", "international units"].includes(u)) return "iu";
  return u;
}

function canonicalUnit(key: string): string {
  for (const suffix of ["_iu", "_mg", "_ug", "_g"]) if (key.endsWith(suffix)) return suffix.slice(1);
  return "";
}

/** Best-effort per-dose nutrient a single-ingredient supplement provides, from its name + dose
 *  (e.g. "Vitamin C" @ 500 mg → { key: "vitamin_c_mg", amount: 500 }). null when unrecognised or
 *  the dose unit can't be converted (e.g. "1 tablet"). Mirrors backend `derive_supplement_nutrients`. */
export function derivedSupplementNutrient(
  name: string | null | undefined,
  dose: number | string | null | undefined,
  doseUnit: string | null | undefined,
): { key: keyof Nutrients; amount: number } | null {
  if (!name) return null;
  const doseVal = typeof dose === "string" ? parseNumber(dose) : dose;
  if (doseVal == null || !Number.isFinite(doseVal) || doseVal <= 0) return null;
  const low = name.toLowerCase();
  const match = NUTRIENT_ALIASES.find(([alias]) => low.includes(alias));
  if (!match) return null;
  const key = match[1];
  const canon = canonicalUnit(key);
  const du = normDoseUnit(doseUnit);
  let amount: number | null = null;
  if (canon === "iu") {
    if (du === "iu") amount = doseVal;
    else if (du in MASS_UG) amount = doseVal * MASS_UG[du] * 40; // µg → IU (1 µg = 40 IU)
  } else if (canon === "mg" || canon === "ug" || canon === "g") {
    if (du in MASS_UG) {
      const ug = doseVal * MASS_UG[du];
      amount = canon === "g" ? ug / 1_000_000 : canon === "mg" ? ug / 1000 : ug;
    }
  }
  if (amount == null || amount <= 0) return null;
  return { key, amount: Math.round(amount * 10000) / 10000 };
}

/** A logged dose that was not skipped. A skipped one answers its reminder and counts as not taken.
 *  TWIN: Android ui/RegimenPresentation.kt and iOS UI/RegimenDaySheet.swift `isTaken`. */
export const isTaken = (intake: { status?: string | null }) => intake.status !== "skipped";

/** Today's doses that are answered, taken or skipped: how many of the day's times are dealt with. */
export const answeredToday = (s: { doses_today: number; skipped_today?: number }) =>
  s.doses_today + (s.skipped_today ?? 0);

/** What follows today's count: " · 1 skipped", or nothing.
 *  TWIN: Android ui/RegimenPresentation.kt and iOS UI/RegimenDaySheet.swift `skippedSuffix`. */
export const skippedSuffix = (n: number) => (n > 0 ? ` · ${n} skipped` : "");

/**
 * How a single day reads on the intake-history heatmap, given the doses logged that day and
 * the regimen's shape. Returns "full" (target met — green), "incomplete" (a PAST day within
 * the regimen where fewer than the target were taken: a missed once-daily or a partial
 * multi-daily — orange), or "off" (outside the regimen window, an as-needed day with no dose,
 * a non-dose day with no dose, or TODAY still in progress — muted). `target` is the day's
 * `expectedDoses` (lib/doseSchedule): 0 on a non-dose day, which is never a miss.
 * TWIN: Android `ui/SupplementsScreen.kt` `levelOf`.
 */
export function adherenceDayLevel(
  day: string,
  count: number,
  opts: { asNeeded: boolean; target: number; effStart: string; endedOn: string | null; today: string },
): "full" | "incomplete" | "off" {
  const { asNeeded, target, effStart, endedOn, today } = opts;
  if (day < effStart || (endedOn && day > endedOn) || day > today) return "off";
  if (asNeeded) return count > 0 ? "full" : "off";
  if (target === 0) return count > 0 ? "full" : "off"; // a non-dose day is never a miss
  if (count >= target) return "full";
  if (day === today) return "off"; // the day isn't over — a shortfall isn't a miss yet
  return "incomplete";
}

/**
 * A row's schedule read through `scheduleOf`, accepting the GENERATED `SupplementOut` shape
 * (hub payloads, archive rows) as well as the app's `Supplement`: their `schedule` types differ
 * nominally, not in content.
 */
export function rowSchedule(
  row: { schedule?: unknown; frequency: string; started_on: string | null; reminder_times?: string[] | null },
  dayIso: string,
): DoseSchedule {
  return scheduleOf(
    {
      schedule: (row.schedule ?? null) as DoseSchedule | null,
      frequency: row.frequency,
      started_on: row.started_on,
      reminder_times: row.reminder_times ?? [],
    },
    dayIso,
  );
}

/** The dates of a regimen row that decide which days count toward adherence. */
type ScoredItem = {
  started_on: string | null;
  ended_on?: string | null;
  spans?: readonly { started_on: string; ended_on?: string | null }[] | null;
  schedule_from?: string | null;
};

/** Whether `day` is inside a recorded period (a pause between two periods expects nothing; a row
 *  without periods has only its dates) and under the current schedule (`schedule_from`). Any other
 *  day has no dose target. TWIN: `app/services/supplement.py` `_in_force`, Android
 *  `ui/RegimenPresentation.kt`, iOS `Screens/SupplementDialogs.swift`. */
export function inForce(item: Pick<ScoredItem, "spans" | "schedule_from">, day: string): boolean {
  if (underEarlierSchedule(item, day)) return false;
  return !item.spans?.length || item.spans.some((s) => s.started_on <= day && (!s.ended_on || day <= s.ended_on));
}

/** The doses `item` has as its target on `day`: null for as-needed, 0 on a day not
 *  {@link inForce}. TWIN: Android `ui/RegimenPresentation.kt`, iOS
 *  `Screens/SupplementDialogs.swift` `doseTarget`. */
export function doseTarget(
  item: Pick<ScoredItem, "spans" | "schedule_from">, schedule: DoseSchedule, day: string,
): number | null {
  const due = expectedDoses(schedule, day);
  return due && !inForce(item, day) ? 0 : due;
}

/** Whether an older schedule set `day`'s doses. Its target is not kept, so such a day is neither
 *  full nor missed. TWIN: Android `ui/RegimenPresentation.kt`, iOS
 *  `Screens/SupplementDialogs.swift` `underEarlierSchedule`. */
export function underEarlierSchedule(item: Pick<ScoredItem, "schedule_from">, day: string): boolean {
  return !!item.schedule_from && day < item.schedule_from;
}

/** What a day of the intake history expected, in words. TWIN: Android
 *  `ui/RegimenPresentation.kt`, iOS `Screens/SupplementDialogs.swift` `doseTargetLabel`. */
export function doseTargetLabel(
  item: Pick<ScoredItem, "spans" | "schedule_from">, schedule: DoseSchedule, day: string,
): string {
  const due = doseTarget(item, schedule, day);
  if (due == null) return "as needed";
  if (underEarlierSchedule(item, day)) return "earlier schedule";
  return due === 0 ? "not scheduled" : `${due} expected`;
}

/** The days of `[windowStart, windowEnd]` that adherence is measured on: active days
 *  {@link inForce}. TWIN: `app/services/supplement.py` `scored_days`, Android
 *  `ui/RegimenPresentation.kt`. */
export function scoredDays(item: ScoredItem, windowStart: string | null, windowEnd: string): string[] {
  if (!item.started_on || !windowEnd) return [];
  const start = windowStart && windowStart > item.started_on ? windowStart : item.started_on;
  const end = item.ended_on && item.ended_on < windowEnd ? item.ended_on : windowEnd;
  const days: string[] = [];
  for (let day = start; day <= end; day = addDaysIso(day, 1)) if (inForce(item, day)) days.push(day);
  return days;
}

/** The regimen's own day at `at`: its schedule's zone, else the caller's `zone`. */
export function regimenDay(schedule: DoseSchedule, zone: string, at: Date): string {
  return todayIn(schedule.tz || zone, at);
}

/** The scored days of a window with the doses expected and logged on them. A dose still due
 *  `today` ({@link regimenDay}) is not missed yet, so today expects no more than was taken, and
 *  no later day counts. */
export function scoredDoses(
  schedule: DoseSchedule,
  item: ScoredItem,
  takenOn: readonly string[],
  windowStart: string | null,
  windowEnd: string,
  today: string,
): { days: number; expected: number; logged: number } {
  const taken = new Map<string, number>();
  for (const d of takenOn) taken.set(d, (taken.get(d) ?? 0) + 1);
  const days = scoredDays(item, windowStart, today < windowEnd ? today : windowEnd);
  let expected = 0;
  let logged = 0;
  for (const day of days) {
    const count = taken.get(day) ?? 0;
    const due = expectedDoses(schedule, day) ?? 0;
    expected += day === today ? Math.min(due, count) : due;
    logged += count;
  }
  return { days: days.length, expected, logged };
}

/**
 * Share of expected doses logged over a window — the server's `compute_adherence`
 * (`min(1, logged / Σ expectedDoses(day))` over {@link scoredDays}) with the window in
 * place of the live "last 30 days". `windowStart` null = from the regimen's start. Null when
 * the schedule has nothing to measure against (as-needed, no start date, too little history, or
 * the regimen ended before the window). Used by the offline viewer's regimen rows and the hub
 * adherence tile — one definition.
 */
export function adherenceOver(
  schedule: DoseSchedule,
  item: ScoredItem,
  takenOn: readonly string[],
  windowStart: string | null,
  windowEnd: string,
  today: string,
): { ratio: number; days: number } | null {
  if (schedule.pattern === "as_needed") return null;
  const { days, expected, logged } = scoredDoses(schedule, item, takenOn, windowStart, windowEnd, today);
  if (days < ADHERENCE_MIN_ACTIVE_DAYS || expected < ADHERENCE_MIN_EXPECTED_DOSES) return null;
  return { ratio: Math.min(1, logged / expected), days };
}
