// Shared client logic for clinical assessments (standardized questionnaires).
//
// TWIN: keep in lockstep with Android `ui/Questionnaires.kt`. The *scoring* is
// authoritative server-side (the server validates answers + computes the score on
// create — see app/services/questionnaire_catalog.py); this file holds only the
// presentation helpers both clients share: the severity → colour map and a *live
// preview* of the score/band as the user answers (purely cosmetic — the server's
// computed score is canonical and is what gets stored/displayed afterwards).

import type {
  AssessmentFlag,
  QuestionnaireBand,
  QuestionnaireDef,
  QuestionnaireItemFlag,
} from "@/lib/types";

// Severity ranks a band by clinical concern (see Band.severity in the catalog). It
// drives the badge colour, NOT the numeric direction — an ability scale (Katz/Lawton,
// where a high score is good) maps full function to "none" and severe dependence to
// "high", so colour is always "more concern = warmer".
export type Severity = "none" | "low" | "moderate" | "high" | "severe";

// Tailwind classes for a severity badge (background + text + border). Muted/green for
// no concern, escalating to red for severe. Works in light + dark (high-contrast mode
// inherits the same tokens).
export function severityBadgeClass(severity: string | null | undefined): string {
  switch (severity) {
    case "severe":
      return "bg-red-100 text-red-800 border-red-200 dark:bg-red-950 dark:text-red-300 dark:border-red-900";
    case "high":
      return "bg-orange-100 text-orange-800 border-orange-200 dark:bg-orange-950 dark:text-orange-300 dark:border-orange-900";
    case "moderate":
      return "bg-amber-100 text-amber-800 border-amber-200 dark:bg-amber-950 dark:text-amber-300 dark:border-amber-900";
    case "low":
      return "bg-yellow-100 text-yellow-800 border-yellow-200 dark:bg-yellow-950 dark:text-yellow-300 dark:border-yellow-900";
    case "none":
      return "bg-emerald-100 text-emerald-800 border-emerald-200 dark:bg-emerald-950 dark:text-emerald-300 dark:border-emerald-900";
    default:
      return "bg-muted text-muted-foreground border-border";
  }
}

// SVG fill for a severity region shaded behind a score chart (MeasurementChart's
// `scoreBands`). Same concern ramp as the badge, at a tint that stays behind the line in
// both themes. Kept beside severityBadgeClass so the two never drift apart.
export function severityBandFill(severity: string | null | undefined): string {
  switch (severity) {
    case "severe":
      return "fill-red-500/[0.13]";
    case "high":
      return "fill-orange-500/[0.12]";
    case "moderate":
      return "fill-amber-500/[0.12]";
    case "low":
      return "fill-yellow-500/[0.10]";
    case "none":
      return "fill-emerald-500/[0.10]";
    default:
      return "fill-muted/30";
  }
}

// The band a score falls into (inclusive ranges). Used for the live preview while
// answering; the stored interpretation comes from the server.
export function bandForScore(def: QuestionnaireDef, score: number): QuestionnaireBand | null {
  for (const b of def.bands) {
    if (score >= b.min && score <= b.max) return b;
  }
  return null;
}

// Live preview score = sum of the selected option values. `answers` maps question id →
// chosen option value. Unanswered questions are simply not yet summed.
export function previewScore(answers: Record<string, number>): number {
  return Object.values(answers).reduce((a, b) => a + b, 0);
}

// True once every question has an answer (so the submit button can enable).
export function allAnswered(def: QuestionnaireDef, answers: Record<string, number>): boolean {
  return def.questions.every((q) => q.id in answers);
}

// A short "who is this for" line built from the catalog's surfacing hints (sex / age
// band). Never a hard gate — purely a suggestion to surface the right instrument.
export function audienceHint(def: QuestionnaireDef): string | null {
  const parts: string[] = [];
  if (def.sex) parts.push(def.sex === "male" ? "Male" : "Female");
  if (def.min_age != null && def.max_age != null) parts.push(`ages ${def.min_age}–${def.max_age}`);
  else if (def.min_age != null) parts.push(`ages ${def.min_age}+`);
  else if (def.max_age != null) parts.push(`up to age ${def.max_age}`);
  return parts.length ? parts.join(" · ") : null;
}

// --- item-level risk flags -------------------------
//
// Some items matter on their own, whatever the total says: PHQ-9 item 9 and EPDS item 10
// (self-harm) are the standard examples. Bands alone couldn't express that, so answering
// PHQ-9 q9 "Nearly every day" and nothing else scored 3/27 and showed a green "Minimal
// depression" badge with no advice. The server computes and stores the fired flags; this is
// the LIVE-PREVIEW twin, so the callout appears while answering, not only after saving.

// Clinical concern, ascending. TWIN: backend `questionnaire_catalog.SEVERITY_RANK`.
export const SEVERITY_RANK: Record<string, number> = {
  none: 0,
  low: 1,
  moderate: 2,
  high: 3,
  severe: 4,
};

/** The instrument's item rules the given answers trip, in declaration order. An unanswered
 *  item never fires — no premature crisis callout halfway down a form. */
export function firedFlags(
  def: QuestionnaireDef,
  answers: Record<string, number>,
): QuestionnaireItemFlag[] {
  return (def.item_flags ?? []).filter((f) => {
    const v = answers[f.question_id];
    return typeof v === "number" && v >= f.min_value;
  });
}

/** `max(band, *flags)` over SEVERITY_RANK — a flag may only RAISE the badge, never lower it.
 *  TWIN: backend `severity_with_flags`, Android `severityWithFlags`, iOS `severityWithFlags`. */
export function severityWithFlags(
  bandSeverity: string | null | undefined,
  flags: { severity: string }[],
): string | null {
  let best = bandSeverity ?? null;
  let bestRank = SEVERITY_RANK[bandSeverity ?? ""] ?? -1;
  for (const f of flags) {
    const rank = SEVERITY_RANK[f.severity] ?? -1;
    if (rank > bestRank) {
      best = f.severity;
      bestRank = rank;
    }
  }
  return best;
}

// A severe total brings up crisis lines only for these categories. TWIN: Android and iOS.
const CRISIS_CATEGORIES = ["mental_health", "substance_use"];

/** True when a fired flag asks for crisis resources, or the band is severe on a questionnaire
 *  they fit. An unknown category counts as fitting, so help is never withheld by mistake.
 *  TWIN: Android `needsCrisisResources`, iOS `needsCrisisResources`. */
export function needsCrisisResources(
  flags: { crisis?: boolean }[],
  bandSeverity: string | null | undefined,
  category: string | undefined,
): boolean {
  if (flags.some((f) => f.crisis)) return true;
  return bandSeverity === "severe" && (category == null || CRISIS_CATEGORIES.includes(category));
}

/** The advice of the severe band a stored score falls into, or null for any other band.
 *  TWIN: Android `severeAdvice`, iOS `severeAdvice`. */
export function severeAdvice(def: QuestionnaireDef | undefined, score: number): string | null {
  const band = def ? bandForScore(def, score) : null;
  return band?.severity === "severe" ? (band.advice ?? null) : null;
}

/** A stored assessment's flags. Rows written before item flags shipped have none, and the server
 *  recomputes them on read — so this is just a null-safe accessor. */
export function assessmentFlags(a: { flags?: AssessmentFlag[] | null }): AssessmentFlag[] {
  return a.flags ?? [];
}

// --- picker: grouping, filtering and relevance ---------------------------

// Curated section order — common, universally-applicable screens first, specialist ones
// after. Anything the catalog adds that isn't listed sorts to the end, alphabetically.
const CATEGORY_ORDER = [
  "mental_health",
  "substance_use",
  "risk",
  "respiratory",
  "digestive",
  "cognition",
  "function",
  "falls",
  "urology",
  "fitness",
] as const;

export const CATEGORY_LABELS: Record<string, string> = {
  mental_health: "Mental health",
  substance_use: "Alcohol & drugs",
  risk: "Long-term risk",
  respiratory: "Breathing",
  digestive: "Gut & digestion",
  cognition: "Memory & thinking",
  function: "Daily living",
  falls: "Falls & balance",
  urology: "Urinary & prostate",
  fitness: "Training & recovery",
};

/** A human label for a category, degrading gracefully so a new catalog category still
 *  renders a section header instead of a blank one. */
export function categoryLabel(category: string): string {
  const known = CATEGORY_LABELS[category];
  if (known) return known;
  const spaced = category.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export type QuestionnaireGroup = { category: string; label: string; defs: QuestionnaireDef[] };

/** Gate new takes, while retaining the definition for historical results and archives.
 * TWIN: Android `canStartQuestionnaire`, iOS `canStartQuestionnaire`. Older catalogs omit it. */
export function canStartQuestionnaire(def: QuestionnaireDef): boolean {
  return def.available_for_new !== false;
}

/** Group instruments by their catalog `category` in the curated order above, preserving
 *  catalog order within each group. Sixteen instruments in one flat list is unusable. */
export function groupByCategory(defs: QuestionnaireDef[]): QuestionnaireGroup[] {
  const byCategory = new Map<string, QuestionnaireDef[]>();
  for (const d of defs) {
    const arr = byCategory.get(d.category) ?? [];
    arr.push(d);
    byCategory.set(d.category, arr);
  }
  const rank = (c: string) => {
    const i = (CATEGORY_ORDER as readonly string[]).indexOf(c);
    return i === -1 ? CATEGORY_ORDER.length : i;
  };
  return [...byCategory.entries()]
    .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
    .map(([category, group]) => ({ category, label: categoryLabel(category), defs: group }));
}

/** Free-text filter over name, short name and description. Blank query = everything. */
export function filterQuestionnaires(defs: QuestionnaireDef[], query: string): QuestionnaireDef[] {
  const q = query.trim().toLowerCase();
  if (!q) return defs;
  return defs.filter((d) =>
    [d.name, d.short_name, d.description].some((s) => (s ?? "").toLowerCase().includes(q)),
  );
}

/** Instruments whose surfacing hints match this person — a RE-ORDERING, never a gate: the
 *  full catalog stays reachable below. Unknown demographics suggest nothing rather than
 *  guessing. */
export function suggestedFor(
  defs: QuestionnaireDef[],
  person: { sex: string | null | undefined; age: number | null | undefined },
): QuestionnaireDef[] {
  if (!person.sex && person.age == null) return [];
  return defs.filter((d) => {
    if (!canStartQuestionnaire(d)) return false;
    if (d.sex && person.sex && d.sex !== person.sex) return false;
    if (d.sex && !person.sex) return false;
    if (person.age != null) {
      if (d.min_age != null && person.age < d.min_age) return false;
      if (d.max_age != null && person.age > d.max_age) return false;
    } else if (d.min_age != null || d.max_age != null) {
      return false;
    }
    // Only count as "suggested" when the instrument actually expressed a preference.
    return d.sex != null || d.min_age != null || d.max_age != null;
  });
}
