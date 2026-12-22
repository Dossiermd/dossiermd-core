import type { MetricType } from "@/lib/types";
import { metricIsPaired } from "@/lib/schedule";
import { measurementDraftError } from "@/lib/measurementBounds";
import { DECIMAL_HINT, formatDecimalInput, parseNumber } from "@/lib/utils";
import {
  distanceToMetres,
  metresToDistanceField,
  nightError,
  resolveWhen,
  type VoiceAction,
  type VoiceApplyRequest,
  type VoiceKind,
} from "@/lib/voice";

/**
 * The confirm card's EDIT MODEL: one `VoiceDraft` per parsed action, what the user changes on
 * the card, and the apply body it becomes. Pure (no React, no network) so the rules — what a
 * kind switch keeps, when a row may be saved, what is sent — are unit-tested in one place.
 * ↔ Android ui/VoiceCard.kt ↔ iOS UI/VoiceCard.swift (dose, selectSupplement, spokenCountNote, rescaleFoodItem).
 */

export type Meal = "breakfast" | "lunch" | "dinner" | "snack";
export const VOICE_MEALS: Meal[] = ["breakfast", "lunch", "dinner", "snack"];
export type UnitSystem = "metric" | "imperial";

/** Water is stored as a custom hydration series in millilitres (app/services/voice_intent.py). */
export const WATER = { metric: "other" as MetricType, custom: "hydration", unit: "ml" };

export interface FoodItemDraft {
  key: string;
  name: string;
  quantity: string;
  servingUnit: string;
  /** Last valid quantity that the displayed nutrients are scaled to, while raw text is incomplete. */
  nutrientQuantity?: number;
  /** Kilocalories as shown/edited. Blank = whatever the nutrients say. */
  kcal: string;
  /** Scaled to `quantity`. Null = NOT FOUND in the catalogue — can't be saved. */
  nutrients: Record<string, number | null> | null;
  confidence: number | null;
}

export interface VoiceDraft {
  key: string;
  /** What the parser proposed — its summary/reason/confidence/candidates stay with the row. */
  original: VoiceAction;
  kind: VoiceKind;
  include: boolean;
  memberId: string;
  date: string;
  time: string;
  // supplement
  supplementId: string | null;
  supplementName: string;
  dose: string;
  // measurement / water
  metric: MetricType | "";
  customName: string;
  value: string;
  value2: string;
  unit: string;
  // sleep
  hours: string;
  minutes: string;
  nightOf: string;
  // dose
  doseKind: string;
  doseName: string;
  doseAmount: string;
  doseUnit: string;
  // journal
  mood: number | null;
  tags: string[];
  journalText: string;
  // symptom
  symptomKind: string;
  severity: string;
  ongoing: boolean;
  // food
  meal: Meal | "";
  items: FoodItemDraft[];
  // exercise
  activity: string;
  durationMin: string;
  distance: string;
}

const str = (n: number | null | undefined): string => (n == null ? "" : formatDecimalInput(n));

/** "" / non-numeric → null; a finite number otherwise. Keeps NaN out of the apply body. */
export function numOrNull(s: string): number | null {
  return parseNumber(s);
}

function kcalOf(n: Record<string, number | null> | null | undefined): string {
  const c = n?.calories;
  return c == null ? "" : formatDecimalInput(Math.round(c));
}

export function isLoggable(kind: VoiceKind): boolean {
  return kind !== "unknown";
}

/** Blank kind-specific fields for `kind`, with the defaults a fresh row of that kind needs. */
function blankFields(kind: VoiceKind): Omit<
  VoiceDraft,
  "key" | "original" | "kind" | "include" | "memberId" | "date" | "time"
> {
  return {
    supplementId: null,
    supplementName: "",
    dose: "",
    metric: kind === "water" ? WATER.metric : "",
    customName: kind === "water" ? WATER.custom : "",
    value: "",
    value2: "",
    unit: kind === "water" ? WATER.unit : "",
    hours: "",
    minutes: "",
    nightOf: "",
    doseKind: "other",
    doseName: "",
    doseAmount: "",
    doseUnit: "",
    mood: null,
    tags: [],
    journalText: "",
    symptomKind: "",
    severity: "",
    ongoing: true,
    meal: kind === "food" ? "snack" : "",
    items: [],
    activity: kind === "exercise" ? "other" : "",
    durationMin: "",
    distance: "",
  };
}

/** Seed a row from what the parser proposed. `when` = the date/time fields for occurred_at. */
export function draftFromAction(
  a: VoiceAction,
  index: number,
  when: { date: string; time: string },
  system: UnitSystem,
): VoiceDraft {
  const dur = a.duration_min ?? null;
  return {
    ...blankFields(a.kind),
    key: `a${index}`,
    original: a,
    kind: a.kind,
    include: isLoggable(a.kind),
    memberId: a.member_id,
    date: when.date,
    time: when.time,
    supplementId: a.supplement_id ?? null,
    supplementName: a.supplement_name ?? "",
    dose: a.intake_dose ?? "",
    metric: a.metric_type ?? (a.kind === "water" ? WATER.metric : ""),
    customName: a.custom_metric ?? (a.kind === "water" ? WATER.custom : ""),
    value: a.value == null ? "" : formatDecimalInput(a.value),
    value2: a.value2 == null ? "" : formatDecimalInput(a.value2),
    unit: a.unit ?? (a.kind === "water" ? WATER.unit : ""),
    hours: a.kind === "sleep" && dur != null ? formatDecimalInput(Math.floor(dur / 60)) : "",
    minutes: a.kind === "sleep" && dur != null ? formatDecimalInput(dur % 60) : "",
    nightOf: a.night_of ?? "",
    doseKind: a.dose_kind ?? "other",
    doseName: a.dose_name ?? "",
    doseAmount: str(a.dose_amount),
    doseUnit: a.dose_unit ?? "",
    mood: a.mood ?? null,
    tags: [...(a.journal_tags ?? [])],
    journalText: a.journal_text ?? "",
    symptomKind: a.symptom_kind ?? "",
    severity: str(a.severity),
    ongoing: a.ongoing ?? true,
    meal: a.meal ?? (a.kind === "food" ? "snack" : ""),
    items: (a.food_items ?? []).map((f, i) => ({
      key: `f${i}`,
      name: f.name,
      quantity: formatDecimalInput(f.quantity ?? 1),
      servingUnit: f.serving_unit ?? "",
      kcal: kcalOf(f.nutrients),
      nutrients: f.nutrients ?? null,
      confidence: f.confidence ?? null,
    })),
    activity: a.activity_type ?? (a.kind === "exercise" ? "other" : ""),
    durationMin: a.kind === "exercise" ? str(a.duration_min) : "",
    distance: a.distance_m != null ? metresToDistanceField(a.distance_m, system) : "",
  };
}

/** Change a misheard kind without starting over: person, time and the checkbox stay; every
 *  kind-specific field is blanked. */
export function switchKind(d: VoiceDraft, kind: VoiceKind): VoiceDraft {
  if (kind === d.kind) return d;
  return {
    ...d,
    ...blankFields(kind),
    kind,
    include: isLoggable(kind),
  };
}

/** Replace a candidate and its dose, including any manual edit.
 *  ↔ Android ui/VoiceCard.kt selectSupplement ↔ iOS UI/VoiceCard.swift selectSupplement */
export function selectSupplement(d: VoiceDraft, supplementId: string): VoiceDraft {
  return {
    ...d,
    supplementId,
    dose: d.original.candidates.find((c) => c.supplement_id === supplementId)?.intake_dose ?? "",
  };
}

/** ↔ Android ui/VoiceCard.kt spokenCountNote ↔ iOS UI/VoiceCard.swift spokenCountNote */
export function spokenCountNote(n: number | null | undefined): string | null {
  if (n == null || n < 2) return null;
  const count = n === 2 ? "two" : n === 3 ? "three" : String(n);
  const repeat = n === 2 ? "if you took both" : "for each one you took";
  return `You said ${count} — this logs one dose. Log it again ${repeat}.`;
}

/** Scale a food line's nutrients (and kcal) when its quantity changes.
 *  ↔ Android ui/VoiceCard.kt rescaleFoodItem ↔ iOS UI/VoiceCard.swift rescaleFoodItem. */
export function rescaleFoodItem(item: FoodItemDraft, quantity: string): FoodItemDraft {
  const prev = item.nutrientQuantity ?? numOrNull(item.quantity);
  const next = numOrNull(quantity);
  if (!item.nutrients || prev == null || next == null || prev <= 0 || next <= 0) {
    return { ...item, quantity, nutrientQuantity: prev ?? undefined };
  }
  const f = next / prev;
  const nutrients = Object.fromEntries(
    Object.entries(item.nutrients).map(([k, v]) => [k, v == null ? null : v * f]),
  );
  return { ...item, quantity, nutrientQuantity: next, nutrients, kcal: kcalOf(nutrients) };
}

/** A person is fixed for a regimen-bound supplement: its id belongs to that person, and the
 *  server 404s it for anyone else. */
export function personLocked(d: VoiceDraft): boolean {
  return d.kind === "supplement" && d.supplementId != null;
}

export function sleepMinutes(d: VoiceDraft): number {
  return Math.round((numOrNull(d.hours) ?? 0) * 60 + (numOrNull(d.minutes) ?? 0));
}

/** The row as a `VoiceAction`, for the headline (`describeIntent`) — what WILL be saved. */
export function draftToAction(d: VoiceDraft, memberName: string, system: UnitSystem): VoiceAction {
  const a = d.original;
  const candidateName = a.candidates.find((c) => c.supplement_id === d.supplementId)?.name;
  const dist = numOrNull(d.distance);
  return {
    ...a,
    kind: d.kind,
    member_id: d.memberId,
    member_name: memberName,
    supplement_id: d.supplementId,
    supplement_name:
      d.supplementId != null ? (candidateName ?? (d.supplementName || null)) : d.supplementName || null,
    intake_dose: d.kind === "supplement" ? d.dose.trim() || null : null,
    metric_type: d.metric || null,
    custom_metric: d.metric === "other" ? d.customName.trim() || null : null,
    value: parseNumber(d.value),
    value2: d.metric && metricIsPaired(d.metric) ? parseNumber(d.value2) : null,
    unit: d.unit.trim() || null,
    duration_min:
      d.kind === "sleep" ? sleepMinutes(d) : d.kind === "exercise" ? numOrNull(d.durationMin) : null,
    dose_name: d.doseName.trim() || null,
    dose_amount: numOrNull(d.doseAmount),
    dose_unit: d.doseUnit.trim() || null,
    mood: d.mood,
    journal_tags: d.tags,
    journal_text: d.journalText.trim() || null,
    symptom_kind: d.symptomKind || null,
    severity: numOrNull(d.severity),
    ongoing: d.ongoing,
    meal: d.meal || null,
    food_items: d.items.map((i) => ({
      name: i.name,
      raw_text: i.name,
      quantity: numOrNull(i.quantity) ?? 1,
      serving_unit: i.servingUnit || null,
      nutrients: i.nutrients,
    })),
    activity_type: d.activity || null,
    distance_m: dist != null ? distanceToMetres(dist, system) : null,
  };
}

/** Blank means the usual dose. TWIN: Android `VoiceDraft.doseAmountProblem` ↔ iOS VoiceCard.swift. */
export function doseAmountProblem(d: Pick<VoiceDraft, "doseAmount">): string | undefined {
  if (!d.doseAmount.trim()) return undefined;
  const amount = parseNumber(d.doseAmount);
  if (amount === null) return DECIMAL_HINT;
  return amount <= 0 ? "Enter a positive amount." : undefined;
}

/** Everything that stops ONE included row from being saved, as short sentences. */
export function draftProblems(
  d: VoiceDraft,
  nowMs: number,
  toIso: (dateIso: string, hhmm: string) => string,
  todayIso: string,
): string[] {
  if (!d.include || !isLoggable(d.kind)) return [];
  const out: string[] = [];
  if (d.kind === "sleep") {
    const e = nightError(d.nightOf, todayIso);
    if (e) out.push(e);
  } else {
    const w = resolveWhen(d.date, d.time, nowMs, toIso, todayIso);
    if ("error" in w) out.push(w.error);
  }
  switch (d.kind) {
    case "supplement":
      if (d.supplementId == null && !d.supplementName.trim()) out.push("Name the supplement.");
      break;
    case "measurement":
      if (!d.metric) out.push("Choose what was measured.");
      else if (d.metric === "other" && !d.customName.trim()) out.push("Name the measurement.");
      if (!d.value.trim()) out.push("Enter the value.");
      else if (d.metric) {
        const refusal = measurementDraftError(d.metric, d.value, metricIsPaired(d.metric) ? d.value2 : null, d.unit);
        if (refusal) out.push(refusal.message);
      } else if (parseNumber(d.value) == null) out.push(DECIMAL_HINT);
      if (d.metric && metricIsPaired(d.metric) && !d.value2.trim())
        out.push("Enter the diastolic value.");
      break;
    case "water":
      if ((parseNumber(d.value) ?? 0) <= 0) out.push("Enter how much water.");
      break;
    case "sleep": {
      const hours = d.hours.trim() ? numOrNull(d.hours) : 0;
      const minutes = d.minutes.trim() ? numOrNull(d.minutes) : 0;
      if (hours == null || minutes == null || hours < 0 || hours > 24 || minutes < 0 || minutes > 59) {
        out.push(DECIMAL_HINT);
        break;
      }
      const m = sleepMinutes(d);
      if (m <= 0) out.push("Enter how long you slept.");
      else if (m > 24 * 60) out.push("Sleep can't be longer than 24 hours.");
      break;
    }
    case "dose": {
      const problem = doseAmountProblem(d);
      if (problem) out.push(problem);
      if (!d.doseName.trim()) out.push("Name the dose.");
      break;
    }
    case "journal":
      if (d.mood == null && !d.journalText.trim() && d.tags.length === 0)
        out.push("Pick a mood or write a note.");
      break;
    case "symptom": {
      if (!d.symptomKind) out.push("Choose the symptom.");
      const s = numOrNull(d.severity);
      if (s != null && (s < 0 || s > 10 || !Number.isInteger(s)))
        out.push("Severity is a whole number from 0 to 10.");
      break;
    }
    case "food":
      if (d.items.length === 0) out.push("Add at least one food, or untick this row.");
      if (d.items.some((i) => i.nutrients == null))
        out.push("Remove the foods that weren't found, or add them from the food diary.");
      if (d.items.some((i) => (numOrNull(i.quantity) ?? 0) <= 0)) out.push("Enter each quantity.");
      if (d.items.some(i => i.kcal.trim() && numOrNull(i.kcal) === null)) out.push(DECIMAL_HINT);
      if (d.items.some(i => (numOrNull(i.kcal) ?? 0) < 0)) out.push("Enter calories of zero or above.");
      break;
    case "exercise": {
      const mins = numOrNull(d.durationMin);
      const dist = numOrNull(d.distance);
      if (d.distance.trim() && dist === null) out.push(DECIMAL_HINT);
      if (mins == null && dist == null) out.push("Enter a duration or a distance.");
      if (mins != null && (mins <= 0 || mins > 24 * 60)) out.push("Enter a duration up to 24 hours.");
      if (dist != null && dist <= 0) out.push("Enter a distance above zero.");
      break;
    }
  }
  return out;
}

/** The apply body for an included row (call only when `draftProblems` is empty). */
export function draftToApply(
  d: VoiceDraft,
  opts: {
    tz: string | null;
    system: UnitSystem;
    nowMs: number;
    toIso: (dateIso: string, hhmm: string) => string;
    todayIso: string;
  },
): VoiceApplyRequest {
  const w =
    d.kind === "sleep" ? { iso: null } : resolveWhen(d.date, d.time, opts.nowMs, opts.toIso, opts.todayIso);
  const occurred_at = "iso" in w ? w.iso : null;
  const body: VoiceApplyRequest = { kind: d.kind, member_id: d.memberId, tz: opts.tz };
  if (occurred_at) body.occurred_at = occurred_at;
  switch (d.kind) {
    case "supplement":
      body.supplement_id = d.supplementId;
      if (d.dose.trim()) body.intake_dose = d.dose.trim();
      // A not-yet-in-regimen item is created-or-reused by name; for an existing one the id is
      // authoritative and no name is sent.
      body.supplement_name = d.supplementId == null ? d.supplementName.trim() : null;
      break;
    case "measurement":
    case "water":
      body.metric_type = d.metric || null;
      body.custom_metric = d.metric === "other" ? d.customName.trim() || null : null;
      body.value = parseNumber(d.value);
      body.value2 = d.metric && metricIsPaired(d.metric) ? parseNumber(d.value2) : null;
      body.unit = d.unit.trim() || null;
      break;
    case "sleep":
      body.duration_min = sleepMinutes(d);
      if (d.nightOf) body.night_of = d.nightOf;
      break;
    case "dose":
      body.dose_kind = d.doseKind || "other";
      body.dose_name = d.doseName.trim();
      body.dose_amount = numOrNull(d.doseAmount);
      body.dose_unit = d.doseUnit.trim() || null;
      break;
    case "journal":
      body.mood = d.mood;
      body.journal_tags = d.tags;
      body.journal_text = d.journalText.trim() || null;
      break;
    case "symptom":
      body.symptom_kind = d.symptomKind;
      body.severity = numOrNull(d.severity);
      body.ongoing = d.ongoing;
      break;
    case "food":
      body.meal = d.meal || "snack";
      body.food_items = d.items.map((i) => {
        const nutrients = { ...(i.nutrients ?? {}) };
        const kcal = numOrNull(i.kcal);
        if (kcal != null) nutrients.calories = kcal;
        return {
          name: i.name.trim() || "Food",
          quantity: numOrNull(i.quantity) ?? 1,
          serving_unit: i.servingUnit.trim() || null,
          nutrients,
          confidence: i.confidence,
        };
      });
      break;
    case "exercise": {
      const dist = numOrNull(d.distance);
      body.activity_type = d.activity || "other";
      const mins = numOrNull(d.durationMin);
      body.duration_min = mins != null ? Math.round(mins) : null;
      body.distance_m = dist != null ? distanceToMetres(dist, opts.system) : null;
      break;
    }
  }
  return body;
}
