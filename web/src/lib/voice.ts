import {
  Activity,
  CircleHelp,
  DropletIcon,
  Dumbbell,
  Moon,
  NotebookPen,
  Pill,
  Stethoscope,
  Syringe,
  Utensils,
  type LucideIcon,
} from "lucide-react";
import { episodeKindLabel } from "@/lib/episodes";
import type { Schemas } from "@/lib/schema";
import { metricLabel } from "@/lib/schedule";
import { addDaysIso, deviceTimeZone, formatDecimalInput, getUserTimeZone, today, zonedHhmm } from "@/lib/utils";
import { activityLabel, M_PER_MILE } from "@/lib/workouts";

/**
 * Presentation + pure helpers for the hands-free VOICE ASSISTANT confirm card (a spoken log →
 * parsed actions → confirm-before-save). Nothing here writes data: the parse and the apply are
 * server-side (one crypto/audit definition — see app/api/voice.py).
 *
 * TWIN (labels + headline + saved line): `web/src/lib/voice.ts` ↔ Android `ui/VoiceCard.kt`
 * `VoiceLabels` ↔ iOS `UI/VoiceCard.swift` `VoiceLabels`. The kind labels, every
 * `describeIntent` headline (= `VoiceLabels.headline`), `UNKNOWN_FALLBACK`, `LOW_CONFIDENCE`,
 * `FOOD_NOT_FOUND`, the time-window errors and `savedMessage` are byte-identical on all three —
 * change them together; `voice.test.ts` ↔ `VoiceCardTest.kt` pin the same vectors. Icons can't
 * be shared across TS/Compose/SwiftUI, so each client maps its own. Shared formatting rules: a
 * custom series is named by its raw name; a distance has at most one decimal, trailing zero
 * dropped ("5 km", "3.1 mi"); missing fields read "a supplement" / "reading" / "a dose" /
 * "a symptom", a food row with no meal is a "Snack", exercise with no activity is "Other".
 * Deliberate platform difference: the web button reads "Confirm & save" (mobile "Confirm & log").
 */
export type VoiceIntentOut = Schemas["VoiceIntentOut"];
export type VoiceAction = Schemas["VoiceAction"];
export type VoiceKind = VoiceAction["kind"];
export type VoiceApplyRequest = Schemas["VoiceApplyRequest"];

/** Kind → the label + icon the confirm card shows. `unknown` = nothing loggable was heard. */
export const VOICE_KINDS: Record<VoiceKind, { label: string; icon: LucideIcon }> = {
  supplement: { label: "Supplement / medication", icon: Pill },
  measurement: { label: "Measurement", icon: Activity },
  water: { label: "Water", icon: DropletIcon },
  sleep: { label: "Sleep", icon: Moon },
  dose: { label: "Dose", icon: Syringe },
  journal: { label: "Mood & journal", icon: NotebookPen },
  symptom: { label: "Symptom", icon: Stethoscope },
  food: { label: "Food", icon: Utensils },
  exercise: { label: "Exercise", icon: Dumbbell },
  unknown: { label: "Not recognised", icon: CircleHelp },
};

/** The kinds a card row can be switched to (every loggable kind, in the order the Type
 *  picker lists them). `unknown` is never a choice — it is what the parser says, not the user. */
export const LOGGABLE_KINDS: Exclude<VoiceKind, "unknown">[] = [
  "supplement",
  "measurement",
  "water",
  "sleep",
  "dose",
  "journal",
  "symptom",
  "food",
  "exercise",
];

/** The realtime resource each saved kind changes ↔ server `_APPLY_RESOURCE` (`app/api/voice.py`). */
export const VOICE_RESOURCE: Record<Exclude<VoiceKind, "unknown">, string> = {
  supplement: "supplements",
  measurement: "measurements",
  water: "measurements",
  sleep: "sleep",
  dose: "doses",
  journal: "journal",
  symptom: "episodes",
  food: "nutrition",
  exercise: "workouts",
};

/** What the card says when an `unknown` action carries no summary of its own. */
export const UNKNOWN_FALLBACK =
  "I didn't catch a loggable action — try rephrasing, e.g. “I took my vitamin D”, “weight is 82 kilos”, or “slept 7 hours”.";
export const LOW_CONFIDENCE = "Low confidence — please double-check this.";
export const FOOD_NOT_FOUND = "Not found — remove it, or add it from the food diary";
export const JOURNAL_SAVED = "Added to your journal";
export const FUTURE_TIME = "That time is in the future.";
export const TOO_FAR_BACK = "Voice can only log things from the last 30 days.";

/** The line an `unknown` row shows: the server's own explanation, else the rephrase hint. */
export function unknownText(summary: string | null | undefined): string {
  return summary?.trim() || UNKNOWN_FALLBACK;
}

/** Whether a row carries the "double-check this" note (never on an `unknown` row). */
export function lowConfidence(kind: VoiceKind, confidence: number): boolean {
  return kind !== "unknown" && confidence < 0.6;
}

/** The success line after a batch saves: "Already logged" for a replay, the journal line when
 *  only journal entries were touched, the server's summary for one row, else a count. */
export function savedMessage(results: { kind: string; summary: string }[], replay: boolean): string {
  if (replay) return "Already logged";
  if (results.length > 0 && results.every((r) => r.kind === "journal")) return JOURNAL_SAVED;
  if (results.length === 1) return results[0].summary;
  return `Logged ${results.length} items`;
}

export function voiceKindLabel(kind: VoiceKind): string {
  return VOICE_KINDS[kind].label;
}
export function voiceKindIcon(kind: VoiceKind): LucideIcon {
  return VOICE_KINDS[kind].icon;
}

/** Minutes → a compact "7h 30m" / "8h" / "45m" duration string. */
export function formatVoiceDuration(min: number): string {
  const h = Math.floor(min / 60);
  const m = Math.round(min % 60);
  if (h && m) return `${h}h ${m}m`;
  if (h) return `${h}h`;
  return `${m}m`;
}

/** At most 2 decimals, trailing zeros dropped (the editable distance field): 5.25 → "5.25". */
function tidy(n: number): string {
  return formatDecimalInput(Math.round(n * 100) / 100);
}

/** Metres → the headline distance in the user's system, one decimal at most: "5 km" / "3.1 mi". */
export function formatVoiceDistance(metres: number, system: "metric" | "imperial"): string {
  const v = metres / (system === "imperial" ? M_PER_MILE : 1000);
  return `${Math.round(v * 10) / 10} ${system === "imperial" ? "mi" : "km"}`;
}

/** Distance typed in the user's system (km or mi) → metres. */
export function distanceToMetres(value: number, system: "metric" | "imperial"): number {
  return system === "imperial" ? value * M_PER_MILE : value * 1000;
}

/** Metres → the number shown in the distance field (km or mi), tidied. */
export function metresToDistanceField(metres: number, system: "metric" | "imperial"): string {
  return tidy(system === "imperial" ? metres / M_PER_MILE : metres / 1000);
}

const nonBlank = (s: string | null | undefined): string | null => s?.trim() || null;

function mealWord(meal: string | null | undefined): string {
  const m = nonBlank(meal) ?? "snack";
  return m.charAt(0).toUpperCase() + m.slice(1);
}

/**
 * A plain-language headline for one action, e.g. "Log Vitamin D3 for Alice". Recomputed from
 * the (possibly user-edited) action so it always describes what WILL be saved. Presentation
 * only — the fields written come from the apply request, not this string.
 */
export function describeIntent(
  out: VoiceAction,
  system: "metric" | "imperial" = "metric",
): string {
  const who = out.member_name;
  switch (out.kind) {
    case "supplement": {
      const dose = nonBlank(out.intake_dose);
      return `Log ${nonBlank(out.supplement_name) ?? "a supplement"}${dose ? ` · ${dose}` : ""} for ${who}`;
    }
    case "measurement": {
      const label =
        nonBlank(out.custom_metric) ?? (out.metric_type ? metricLabel(out.metric_type) : "reading");
      const value = out.value2 != null ? `${out.value ?? ""}/${out.value2}` : `${out.value ?? ""}`;
      const unit = out.unit ? ` ${out.unit}` : "";
      return `Log ${label} ${value}${unit} for ${who}`.replace(/\s+/g, " ").trim();
    }
    case "water":
      return `Log ${out.value ?? ""} ml of water for ${who}`.replace(/\s+/g, " ").trim();
    case "sleep":
      return `Log ${formatVoiceDuration(out.duration_min ?? 0)} of sleep for ${who}`;
    case "dose": {
      const amount =
        out.dose_amount != null ? `${out.dose_amount}${out.dose_unit ? ` ${out.dose_unit}` : ""} ` : "";
      return `Log ${amount}${nonBlank(out.dose_name) ?? "a dose"} for ${who}`;
    }
    case "journal":
      return out.mood != null ? `Log mood ${out.mood}/5 for ${who}` : `Add a journal note for ${who}`;
    case "symptom": {
      const kind = nonBlank(out.symptom_kind);
      const label = kind ? episodeKindLabel(kind) : "a symptom";
      const sev = out.severity != null ? ` · ${out.severity}/10` : "";
      return `Log ${label}${sev} for ${who}`;
    }
    case "food": {
      const n = out.food_items.length;
      return `Log ${mealWord(out.meal)}: ${n} ${n === 1 ? "item" : "items"} for ${who}`;
    }
    case "exercise": {
      const label = activityLabel(nonBlank(out.activity_type) ?? "other");
      const dist = out.distance_m != null ? ` · ${formatVoiceDistance(out.distance_m, system)}` : "";
      const mins = out.duration_min != null ? ` · ${out.duration_min} min` : "";
      return `Log ${label}${dist}${mins} for ${who}`;
    }
    default:
      return unknownText(out.summary);
  }
}

/** The actions of a parse, in spoken order. An older server sends only the top-level fields. */
export function intentActions(out: VoiceIntentOut): VoiceAction[] {
  if (out.actions && out.actions.length > 0) return out.actions;
  const { actions: _a, transcript: _t, tier: _tier, ...first } = out;
  return [first];
}

/** The zone "yesterday" means: the account's timezone, else the device's. Sent on parse AND
 *  apply so both agree on the calendar day. */
export function voiceTimeZone(): string | null {
  const account = getUserTimeZone();
  if (account) return account;
  return deviceTimeZone();
}

/** An instant's calendar date (YYYY-MM-DD) in the account zone (else device-local). */
export function zonedYmd(iso: string | null | undefined): string {
  if (!iso) return "";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  const tz = getUserTimeZone();
  return new Date(t).toLocaleDateString("en-CA", tz ? { timeZone: tz } : undefined);
}

/** The date + time fields a parsed `occurred_at` pre-fills (blank = "now"). */
export function whenFields(occurredAt: string | null | undefined): { date: string; time: string } {
  if (!occurredAt) return { date: "", time: "" };
  return { date: zonedYmd(occurredAt), time: zonedHhmm(occurredAt) };
}

/** How far back a voice log may reach — the server refuses anything older (app/api/voice.py). */
export const MAX_BACKDATE_DAYS = 30;

/**
 * The card's date/time fields → the `occurred_at` to send, or an inline error. Both blank = now
 * (nothing sent). A date without a time is that day's midday (today: now); a time without a
 * date is today. `toIso` turns a wall-clock date + "HH:mm" into the instant in the account zone
 * (`zonedIso`), injected so this stays testable.
 */
export function resolveWhen(
  date: string,
  time: string,
  nowMs: number,
  toIso: (dateIso: string, hhmm: string) => string,
  todayIso: string = today(),
): { iso: string | null } | { error: string } {
  if (!date && !time) return { iso: null };
  const d = date || todayIso;
  if (!time && d === todayIso) return { iso: null };
  const iso = toIso(d, time || "12:00");
  const at = Date.parse(iso);
  if (Number.isNaN(at)) return { error: "That date or time isn't valid." };
  if (at > nowMs) return { error: FUTURE_TIME };
  if (at < nowMs - MAX_BACKDATE_DAYS * 86_400_000) return { error: TOO_FAR_BACK };
  return { iso };
}

/** A sleep row's "Night of" date → an inline error, or null when it can be sent. */
export function nightError(nightOf: string, todayIso: string = today()): string | null {
  if (!nightOf) return null;
  if (nightOf > todayIso) return FUTURE_TIME;
  if (nightOf < addDaysIso(todayIso, -MAX_BACKDATE_DAYS)) return TOO_FAR_BACK;
  return null;
}

/** The longest `hints` the transcribe endpoint accepts. */
export const HINTS_MAX = 600;

/**
 * Non-private regimen names as a Whisper prompt (`hints`): distinct, in order, comma-joined,
 * cut at a whole name so the prompt never ends mid-word, and never over `HINTS_MAX` chars.
 */
export function transcribeHints(items: {
  name?: string | null;
  exclude_from_processing?: boolean | null;
}[]): string {
  const seen = new Set<string>();
  let out = "";
  for (const item of items) {
    if (item.exclude_from_processing !== false) continue;
    const name = (item.name ?? "").replace(/\s+/g, " ").trim();
    if (!name || seen.has(name.toLowerCase())) continue;
    seen.add(name.toLowerCase());
    const next = out ? `${out}, ${name}` : name;
    if (next.length > HINTS_MAX) break;
    out = next;
  }
  return out;
}

/** A fresh Idempotency-Key (8–64 of [A-Za-z0-9_-]) for one confirm attempt. */
export function newIdempotencyKey(): string {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  } catch {
    return `v${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`;
  }
}
