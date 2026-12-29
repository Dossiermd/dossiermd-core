import { alignByDay, pearson } from "@/lib/analytics";
import { formatDate, formatDecimalInput, getUserTimeZone, parseNumber, today, zonedHhmm, zonedIso } from "@/lib/utils";

// Shared episode/flare helpers. TWIN: keep in lockstep with Android `ui/EpisodesScreen.kt`
// and iOS `Screens/EpisodesScreen.swift` (EPISODE_KINDS + episodeKindLabel + episodeDay).
// The kind is Tier-1 (encrypted) by design — never a column — so all per-kind grouping/
// filtering happens client-side over the decrypted list.

/** The instants a typed episode covers. The date and clock time are read in the account's zone.
 *  The end is added as elapsed time, in whole minutes, so an episode across a clock change lasts
 *  what the person typed. No clock time means noon; no end when ongoing or the duration is not
 *  positive. TWIN: Android and iOS `episodeWindow`. */
export function episodeWindow(date: string, time: string, hours: number | null, tz?: string): { started: string; ended: string | null } {
  const started = zonedIso(date, time || "12:00", tz);
  const ended = hours != null && hours > 0
    ? new Date(Date.parse(started) + Math.round(hours * 60) * 60_000).toISOString()
    : null;
  return { started, ended };
}

export type DurationUnit = "minutes" | "hours";

/** The longest episode that can be typed: 30 days. Anything longer is an ongoing one that ended.
 *  TWIN: Android and iOS `EPISODE_MAX_HOURS`. */
export const EPISODE_MAX_HOURS = 720;

/** Quick-pick durations, so a finished episode is one tap. TWIN: Android and iOS. */
export const EPISODE_DURATION_PRESETS: { label: string; value: string; unit: DurationUnit }[] = [
  { label: "20 min", value: "20", unit: "minutes" },
  { label: "30 min", value: "30", unit: "minutes" },
  { label: "1 hour", value: "1", unit: "hours" },
  { label: "2 hours", value: "2", unit: "hours" },
];

/** A typed duration in whole minutes; null unless it is a number from one minute to
 *  `EPISODE_MAX_HOURS`. TWIN: Android and iOS `episodeMinutes`. */
export function episodeMinutes(raw: string, unit: DurationUnit): number | null {
  const typed = parseNumber(raw);
  if (typed == null) return null;
  const minutes = unit === "hours" ? typed * 60 : typed;
  return minutes <= EPISODE_MAX_HOURS * 60 && Math.round(minutes) >= 1 ? Math.round(minutes) : null;
}

/** What is wrong with a typed duration; null for a good one and for an empty field.
 *  TWIN: Android and iOS `episodeDurationError`. */
export function episodeDurationError(raw: string, unit: DurationUnit): string | null {
  if (raw.trim() === "" || episodeMinutes(raw, unit) != null) return null;
  return (parseNumber(raw) ?? 0) * (unit === "hours" ? 60 : 1) > EPISODE_MAX_HOURS * 60
    ? `Enter ${EPISODE_MAX_HOURS} hours (30 days) or less.`
    : "Enter a positive duration.";
}

/** What the form shows and the person can change. `kind` is the stored value. */
export interface EpisodeDraft {
  kind: string;
  date: string;
  time: string;
  ongoing: boolean;
  duration: string;
  unit: DurationUnit;
  severity: number | null;
  notes: string;
  aura: boolean;
}

/** A stored episode as the form shows it: whole hours as hours, anything else as minutes.
 *  TWIN: Android and iOS `episodeDraft`. */
export function episodeDraft(e: EpisodeItem): EpisodeDraft {
  const minutes = e.ended_at ? Math.round((Date.parse(e.ended_at) - Date.parse(e.started_at)) / 60_000) : null;
  const unit = minutes && minutes % 60 === 0 ? "hours" : "minutes";
  return {
    kind: e.kind,
    date: episodeDay(e),
    time: zonedHhmm(e.started_at),
    ongoing: !e.ended_at,
    duration: minutes == null ? "" : formatDecimalInput(unit === "hours" ? minutes / 60 : minutes),
    unit,
    severity: e.severity,
    notes: e.notes ?? "",
    aura: e.fields?.aura === "yes",
  };
}

/** Whether the draft still holds the episode's own length: it needs no check, so a stored one that
 *  is longer than can be typed doesn't block another change. TWIN: Android and iOS. */
export function keepsEpisodeLength(e: EpisodeItem, draft: EpisodeDraft): boolean {
  const was = episodeDraft(e);
  if (draft.ongoing || was.ongoing) return false;
  const typed = episodeMinutes(draft.duration, draft.unit);
  return typed != null
    ? typed === episodeMinutes(was.duration, was.unit)
    : draft.duration === was.duration && draft.unit === was.unit;
}

/** Only what the person changed, for PATCH: an untouched start or length keeps its seconds, a
 *  moved start keeps the length, and every other key in `fields` stays. TWIN: Android and iOS
 *  `episodeChanges`. */
export function episodeChanges(e: EpisodeItem, draft: EpisodeDraft): Record<string, unknown> {
  const was = episodeDraft(e);
  const changes: Record<string, unknown> = {};
  const moved = draft.date !== was.date || draft.time !== was.time;
  const started = moved ? episodeWindow(draft.date, draft.time, null).started : e.started_at;
  if (moved) changes.started_at = started;
  if (draft.ongoing) {
    if (e.ended_at) changes.ended_at = null;
  } else {
    const kept = keepsEpisodeLength(e, draft);
    if (moved || !kept) {
      const length = kept
        ? Date.parse(e.ended_at!) - Date.parse(e.started_at)
        : (episodeMinutes(draft.duration, draft.unit) ?? 0) * 60_000;
      changes.ended_at = new Date(Date.parse(started) + length).toISOString();
    }
  }
  if (draft.kind !== was.kind) changes.kind = draft.kind;
  if (draft.severity !== was.severity) changes.severity = draft.severity;
  if (draft.notes !== was.notes) changes.notes = draft.notes.trim() || null;
  // The switch is shown only for some kinds: a new kind without it drops the answer.
  const aura = AURA_KINDS.has(draft.kind) ? draft.aura : was.aura && draft.kind === was.kind;
  if (aura !== was.aura) {
    const { aura: _was, ...others } = e.fields ?? {};
    const fields = aura ? { ...others, aura: "yes" } : others;
    changes.fields = Object.keys(fields).length > 0 ? fields : null;
  }
  return changes;
}

/** When a dose change on `date` is stamped: midday in the account's zone, so the marker stays on the
 *  day picked, or now while today's midday is still to come. TWIN: Android and iOS
 *  `doseChangeStart`. */
export function doseChangeStart(date: string, now: Date = new Date()): string {
  const noon = episodeWindow(date, "12:00", null).started;
  return date === today(now) && now.getTime() < Date.parse(noon) ? now.toISOString() : noon;
}

export interface EpisodeItem {
  id: string;
  member_id: string;
  started_at: string;
  ended_at: string | null;
  kind: string;
  severity: number | null;
  notes: string | null;
  fields: Record<string, string> | null;
}

// Common kinds offered by the log dialog — suggestions, not a closed set (any custom
// kind saves as free text, like custom measurement names). Two families: recurring
// flares/attacks of a condition you carry, then one-off bouts of ordinary illness (a
// dose of flu, a stomach bug) — those are episodes too, and without them in the list
// nothing tells you where a week of flu belongs. The boundary between an incident record
// type and the Episode model is tracked as an issue.
export const EPISODE_KINDS: { value: string; label: string }[] = [
  { value: "migraine", label: "Migraine" },
  { value: "headache", label: "Headache" },
  { value: "asthma_attack", label: "Asthma attack" },
  { value: "ibd_flare", label: "IBD flare" },
  { value: "gut_flare", label: "Gut / IBS flare" },
  { value: "pain_flare", label: "Pain flare" },
  { value: "hot_flush", label: "Hot flush" },
  { value: "night_sweat", label: "Night sweat" },
  { value: "seizure", label: "Seizure" },
  { value: "hypo", label: "Hypo (low blood sugar)" },
  { value: "panic_attack", label: "Panic attack" },
  { value: "allergy_reaction", label: "Allergic reaction" },
  { value: "vertigo", label: "Vertigo / dizziness" },
  { value: "pots_flare", label: "POTS flare" },
  { value: "flu", label: "Flu" },
  { value: "cold", label: "Cold" },
  { value: "covid", label: "COVID-19" },
  { value: "fever", label: "Fever" },
  { value: "sore_throat", label: "Sore throat" },
  { value: "chest_infection", label: "Chest infection" },
  { value: "stomach_bug", label: "Stomach bug" },
  { value: "food_poisoning", label: "Food poisoning" },
  { value: "uti", label: "UTI" },
  { value: "sprain", label: "Sprain / strain" },
  { value: "dose_change", label: "Medication dose change" },
];

/** 0-10 severity anchors as a plain word. TWIN: Android and iOS `episodeSeverityWord`. */
export const severityWord = (v: number) => (v === 0 ? "None" : v <= 3 ? "Mild" : v <= 6 ? "Moderate" : "Severe");
/** Kinds where an "aura" flag is meaningful (migraine hub badge). TWIN: Android and iOS. */
export const AURA_KINDS = new Set(["migraine", "headache"]);

const KIND_LABEL = Object.fromEntries(EPISODE_KINDS.map((k) => [k.value, k.label]));

export function episodeKindLabel(kind: string): string {
  return (
    KIND_LABEL[kind] ?? kind.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())
  );
}

/**
 * The calendar day an episode started (YYYY-MM-DD), for the day-grouped surfaces that
 * merge episodes with dated records — the person timeline, the archive viewer's history.
 * Deliberately NOT `started_at.slice(0, 10)`: an episode that starts at 23:30 would be
 * filed under the following UTC day and sort ahead of things that happened after it.
 * The day is resolved in the ACCOUNT timezone (device-local when unset), the same
 * `en-CA` idiom `today()` uses, so a timeline groups identically on every device.
 * TWIN: Android `episodeDay` (via `displayZone()`), iOS `episodeDay`.
 */
export function episodeDay(e: EpisodeItem): string {
  const tz = getUserTimeZone();
  return new Date(e.started_at).toLocaleDateString("en-CA", tz ? { timeZone: tz } : undefined);
}

/** Duration line, e.g. "3 h 30 m" — or "ongoing" while the episode has no end. */
export function episodeDuration(e: EpisodeItem): string {
  if (!e.ended_at) return "ongoing";
  const ms = new Date(e.ended_at).getTime() - new Date(e.started_at).getTime();
  if (ms <= 0) return "—";
  const mins = Math.round(ms / 60_000);
  if (mins < 60) return `${mins} m`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return m ? `${h} h ${m} m` : `${h} h`;
}

/** The value stored for a typed kind: a listed one's own, else the text itself. */
export function episodeKindValue(text: string): string {
  const typed = text.trim().toLowerCase();
  return EPISODE_KINDS.find((k) => k.label.toLowerCase() === typed)?.value ?? typed.replace(/\s+/g, "_");
}

/** The hour before an episode to the hour after it, or to now while it is ongoing: where its
 *  glucose readings are looked for. TWIN: Android and iOS `episodeSurroundings`. */
export function episodeSurroundings(e: EpisodeItem, now: number = Date.now()): { start: string; end: string } {
  const hour = 3_600_000;
  return {
    start: new Date(Date.parse(e.started_at) - hour).toISOString(),
    end: new Date(e.ended_at ? Date.parse(e.ended_at) + hour : now).toISOString(),
  };
}

/** The label under a month's bar: "May", and "Jan 2027" where a year begins.
 *  TWIN: Android and iOS `episodeMonthLabel`. */
export function episodeMonthLabel(month: string): string {
  return formatDate(`${month}-01`, month.endsWith("-01") ? { month: "short", year: "numeric" } : { month: "short" });
}

/** The month counts in words, for a screen reader. TWIN: Android and iOS `episodeMonthsSpoken`. */
export function episodeMonthsSpoken(monthly: { month: string; count: number }[]): string {
  return monthly
    .map((m) => `${formatDate(`${m.month}-01`, { month: "short", year: "numeric" })}: ${m.count} ${m.count === 1 ? "episode" : "episodes"}`)
    .join(", ");
}

/** Episodes-per-month counts (newest last) over the trailing `months`, for the
 *  frequency summary. Month key = YYYY-MM of `episodeDay`, in the account's zone. */
export function episodesPerMonth(
  episodes: EpisodeItem[],
  months = 6,
): { month: string; count: number }[] {
  const thisMonth = new Date(`${today().slice(0, 7)}-01T00:00:00Z`);
  const out: { month: string; count: number }[] = [];
  for (let i = months - 1; i >= 0; i--) {
    const first = new Date(thisMonth);
    first.setUTCMonth(first.getUTCMonth() - i);
    const key = first.toISOString().slice(0, 7);
    out.push({ month: key, count: 0 });
  }
  const index = new Map(out.map((o, i) => [o.month, i]));
  for (const e of episodes) {
    const i = index.get(episodeDay(e).slice(0, 7));
    if (i !== undefined) out[i].count++;
  }
  return out;
}

/**
 * "What precedes my episodes?" — correlate PRIOR-DAY factor values (sleep duration,
 * a metric's day value) against whether an episode of the filtered kind happened the
 * NEXT day, over the days the factor was observed. Point-biserial via `pearson`
 * (binary outcome), gated on n ≥ 8 observed days AND ≥ 3 episode days so tiny
 * samples don't masquerade as insight. Local, zero egress — Tier-1 math stays
 * client-side. TWIN: Android `ui/EpisodesScreen.kt` `episodeTriggerCorrelations`.
 */
export interface TriggerFactor {
  label: string;
  /** day (YYYY-MM-DD) → the factor's value on that day. */
  byDay: Map<string, number>;
}

export interface TriggerCorrelation {
  label: string;
  r: number;
  n: number;
  episodeDays: number;
}

const nextDay = (day: string): string => {
  const d = new Date(`${day}T12:00:00`);
  d.setDate(d.getDate() + 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(
    d.getDate(),
  ).padStart(2, "0")}`;
};

export function episodeTriggerCorrelations(
  episodes: EpisodeItem[],
  factors: TriggerFactor[],
): TriggerCorrelation[] {
  const episodeDays = new Set(episodes.map(episodeDay));
  const out: TriggerCorrelation[] = [];
  for (const f of factors) {
    // Outcome on the day AFTER each observed factor day.
    const outcome = new Map<string, number>();
    for (const day of f.byDay.keys()) outcome.set(day, episodeDays.has(nextDay(day)) ? 1 : 0);
    const { xs, ys, n } = alignByDay(f.byDay, outcome);
    const hits = ys.filter((y) => y === 1).length;
    if (n < 8 || hits < 3 || hits === n) continue;
    const r = pearson(xs, ys);
    if (r == null) continue;
    out.push({ label: f.label, r, n, episodeDays: hits });
  }
  return out.sort((a, b) => Math.abs(b.r) - Math.abs(a.r));
}
