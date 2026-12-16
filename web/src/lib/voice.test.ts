import { describe, expect, it } from "vitest";
import {
  FOOD_NOT_FOUND,
  HINTS_MAX,
  LOW_CONFIDENCE,
  LOGGABLE_KINDS,
  UNKNOWN_FALLBACK,
  VOICE_KINDS,
  describeIntent,
  distanceToMetres,
  formatVoiceDistance,
  intentActions,
  lowConfidence,
  newIdempotencyKey,
  nightError,
  resolveWhen,
  savedMessage,
  transcribeHints,
  type VoiceAction,
  type VoiceIntentOut,
} from "./voice";

const base: VoiceAction = {
  kind: "unknown",
  confidence: 0.9,
  summary: "",
  member_id: "m1",
  member_name: "Alice",
  candidates: [],
  journal_tags: [],
  food_items: [],
};
const a = (over: Partial<VoiceAction>): VoiceAction => ({ ...base, ...over });

// The twin table (Android `ui/VoiceAssistant.kt VoiceLabels` ↔ iOS `VoiceLabels`) — these
// literals must match byte for byte on all three clients.
describe("VoiceLabels twin", () => {
  it("kind labels", () => {
    expect(Object.fromEntries(Object.entries(VOICE_KINDS).map(([k, v]) => [k, v.label]))).toEqual({
      supplement: "Supplement / medication",
      measurement: "Measurement",
      water: "Water",
      sleep: "Sleep",
      dose: "Dose",
      journal: "Mood & journal",
      symptom: "Symptom",
      food: "Food",
      exercise: "Exercise",
      unknown: "Not recognised",
    });
    expect(LOGGABLE_KINDS).not.toContain("unknown");
    expect(LOGGABLE_KINDS).toHaveLength(9);
  });

  // The exact vectors Android `VoiceCardTest.kt` (and iOS `VoiceCardTests.swift`) pin.
  it("includes the recorded dose in the supplement headline", () => {
    expect(describeIntent(a({ kind: "supplement", member_name: "Alex", supplement_name: "Vitamin D3", intake_dose: "1000 IU (half dose)" }))).toBe(
      "Log Vitamin D3 · 1000 IU (half dose) for Alex",
    );
  });

  it("headlines per kind", () => {
    const alex = (over: Partial<VoiceAction>) => a({ member_name: "Alex", ...over });
    expect(describeIntent(alex({ kind: "supplement", supplement_name: "Vitamin D3" }))).toBe("Log Vitamin D3 for Alex");
    expect(
      describeIntent(alex({ kind: "measurement", metric_type: "blood_pressure", value: 120, value2: 80, unit: "mmHg" })),
    ).toBe("Log Blood pressure 120/80 mmHg for Alex");
    expect(describeIntent(alex({ kind: "measurement", metric_type: "weight", value: 82.5, unit: "kg" }))).toBe(
      "Log Weight 82.5 kg for Alex",
    );
    expect(
      describeIntent(
        alex({ kind: "measurement", metric_type: "other", custom_metric: "Ketones", value: 1.2, unit: "mmol/L" }),
      ),
    ).toBe("Log Ketones 1.2 mmol/L for Alex");
    expect(describeIntent(alex({ kind: "water", value: 250 }))).toBe("Log 250 ml of water for Alex");
    expect(describeIntent(alex({ kind: "sleep", duration_min: 450 }))).toBe("Log 7h 30m of sleep for Alex");
    expect(describeIntent(alex({ kind: "sleep", duration_min: 480 }))).toBe("Log 8h of sleep for Alex");
    expect(describeIntent(alex({ kind: "sleep", duration_min: 45 }))).toBe("Log 45m of sleep for Alex");
    expect(
      describeIntent(alex({ kind: "dose", dose_name: "Novorapid", dose_amount: 8, dose_unit: "units" })),
    ).toBe("Log 8 units Novorapid for Alex");
    expect(describeIntent(alex({ kind: "dose", dose_name: "Paracetamol" }))).toBe("Log Paracetamol for Alex");
    expect(describeIntent(alex({ kind: "journal", mood: 4 }))).toBe("Log mood 4/5 for Alex");
    expect(describeIntent(alex({ kind: "journal", journal_text: "tired" }))).toBe("Add a journal note for Alex");
    expect(describeIntent(alex({ kind: "symptom", symptom_kind: "migraine", severity: 6 }))).toBe(
      "Log Migraine · 6/10 for Alex",
    );
    expect(describeIntent(alex({ kind: "symptom", symptom_kind: "headache" }))).toBe("Log Headache for Alex");
    const item = (name: string) => ({ name, raw_text: name, quantity: 1, nutrients: { calories: 100 } });
    expect(describeIntent(alex({ kind: "food", meal: "lunch", food_items: [item("banana"), item("toast")] }))).toBe(
      "Log Lunch: 2 items for Alex",
    );
    expect(describeIntent(alex({ kind: "food", meal: "breakfast", food_items: [item("banana")] }))).toBe(
      "Log Breakfast: 1 item for Alex",
    );
    const run = alex({ kind: "exercise", activity_type: "running", distance_m: 5000, duration_min: 28 });
    expect(describeIntent(run)).toBe("Log Running · 5 km · 28 min for Alex");
    expect(describeIntent(run, "imperial")).toBe("Log Running · 3.1 mi · 28 min for Alex");
    expect(describeIntent(alex({ kind: "exercise", activity_type: "yoga", duration_min: 30 }))).toBe(
      "Log Yoga · 30 min for Alex",
    );
  });

  it("null-field fallbacks", () => {
    const alex = (over: Partial<VoiceAction>) => a({ member_name: "Alex", ...over });
    expect(describeIntent(alex({ kind: "supplement" }))).toBe("Log a supplement for Alex");
    expect(describeIntent(alex({ kind: "dose", dose_name: " " }))).toBe("Log a dose for Alex");
    expect(describeIntent(alex({ kind: "symptom" }))).toBe("Log a symptom for Alex");
    expect(describeIntent(alex({ kind: "food", food_items: [] }))).toBe("Log Snack: 0 items for Alex");
    expect(describeIntent(alex({ kind: "exercise", duration_min: 20 }))).toBe("Log Other · 20 min for Alex");
  });

  it("the saved line", () => {
    const results = [
      { kind: "food", summary: "Logged" },
      { kind: "journal", summary: "Added to your journal" },
      { kind: "supplement", summary: "Logged" },
    ];
    expect(savedMessage(results, false)).toBe("Logged 3 items");
    expect(savedMessage(results.slice(1, 2), false)).toBe("Added to your journal");
    expect(savedMessage(results.slice(0, 1), false)).toBe("Logged");
    expect(savedMessage([], true)).toBe("Already logged");
  });

  it("low-confidence note below 0.6, never on an unknown row", () => {
    expect(lowConfidence("measurement", 0.59)).toBe(true);
    expect(lowConfidence("measurement", 0.6)).toBe(false);
    expect(lowConfidence("unknown", 0.1)).toBe(false);
    expect(LOW_CONFIDENCE).toBe("Low confidence — please double-check this.");
    expect(FOOD_NOT_FOUND).toBe("Not found — remove it, or add it from the food diary");
  });

  it("unknown shows its summary, else the fallback", () => {
    expect(describeIntent(a({ kind: "unknown", summary: "Sounds like you didn't take it — nothing logged." }))).toBe(
      "Sounds like you didn't take it — nothing logged.",
    );
    expect(describeIntent(a({ kind: "unknown", summary: "  " }))).toBe(UNKNOWN_FALLBACK);
    expect(UNKNOWN_FALLBACK).toBe(
      "I didn't catch a loggable action — try rephrasing, e.g. “I took my vitamin D”, “weight is 82 kilos”, or “slept 7 hours”.",
    );
  });
});

describe("intentActions", () => {
  it("uses actions[] when present, else the top-level single action", () => {
    const one = a({ kind: "water", value: 250 });
    const two = a({ kind: "sleep", duration_min: 420 });
    const out: VoiceIntentOut = { ...one, transcript: "x", tier: "grammar", actions: [one, two] };
    expect(intentActions(out)).toEqual([one, two]);
    const legacy: VoiceIntentOut = { ...one, transcript: "x", tier: "grammar", actions: [] };
    expect(intentActions(legacy)).toEqual([one]);
  });
});

describe("resolveWhen", () => {
  const now = Date.parse("2026-09-28T12:00:00Z");
  const toIso = (d: string, t: string) => new Date(`${d}T${t}:00Z`).toISOString();
  const today = "2026-09-28";

  it("blank means now", () => {
    expect(resolveWhen("", "", now, toIso, today)).toEqual({ iso: null });
    expect(resolveWhen(today, "", now, toIso, today)).toEqual({ iso: null });
  });

  it("builds the instant from date + time, a bare past date at midday", () => {
    expect(resolveWhen("2026-09-27", "08:30", now, toIso, today)).toEqual({ iso: "2026-09-27T08:30:00.000Z" });
    expect(resolveWhen("2026-09-27", "", now, toIso, today)).toEqual({ iso: "2026-09-27T12:00:00.000Z" });
    expect(resolveWhen("", "07:15", now, toIso, today)).toEqual({ iso: "2026-09-28T07:15:00.000Z" });
  });

  it("blocks the future and anything past the 30-day window", () => {
    expect(resolveWhen(today, "13:00", now, toIso, today)).toEqual({ error: "That time is in the future." });
    const old = resolveWhen("2026-08-01", "09:00", now, toIso, today);
    expect("error" in old && old.error).toMatch(/30 days/);
  });
});

describe("nightError", () => {
  it("bounds the night like the server", () => {
    expect(nightError("", "2026-09-28")).toBeNull();
    expect(nightError("2026-09-28", "2026-09-28")).toBeNull();
    expect(nightError("2026-09-29", "2026-09-28")).toMatch(/future/);
    expect(nightError("2026-08-29", "2026-09-28")).toBeNull(); // exactly 30 days back
    expect(nightError("2026-08-28", "2026-09-28")).toMatch(/30 days/);
  });
});

describe("transcribeHints", () => {
  const publicName = (name: string | null | undefined) => ({ name, exclude_from_processing: false });
  it("dedupes, joins and caps at a whole name", () => {
    expect(
      transcribeHints(["Vitamin D3", " vitamin d3 ", "Levothyroxine", null, ""].map(publicName)),
    ).toBe("Vitamin D3, Levothyroxine");
    const many = Array.from({ length: 100 }, (_, i) => `Supplement number ${i}`);
    const out = transcribeHints(many.map(publicName));
    expect(out.length).toBeLessThanOrEqual(HINTS_MAX);
    expect(out.endsWith(",")).toBe(false);
    expect(out.split(", ").every((n) => /^Supplement number \d+$/.test(n))).toBe(true);
  });
  it("includes only explicitly non-private regimen names", () => {
    expect(
      transcribeHints([
        publicName("Vitamin D3"),
        { name: "SECRET-HRT", exclude_from_processing: true },
        { name: "UNKNOWN-PRIVACY" },
        { name: "NULL-PRIVACY", exclude_from_processing: null },
        publicName("Levothyroxine"),
      ]),
    ).toBe("Vitamin D3, Levothyroxine");
  });
});

describe("distance + keys", () => {
  it("converts km/mi to metres and back", () => {
    expect(distanceToMetres(5, "metric")).toBe(5000);
    expect(distanceToMetres(1, "imperial")).toBeCloseTo(1609.344);
    expect(formatVoiceDistance(5250, "metric")).toBe("5.3 km");
  });

  it("mints keys the server accepts", () => {
    for (let i = 0; i < 20; i++) expect(newIdempotencyKey()).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  });
});
