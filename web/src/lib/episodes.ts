import { alignByDay, pearson } from "@/lib/analytics";
import { getUserTimeZone, today, zonedIso } from "@/lib/utils";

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
    ? new Date(Date.parse(started) + Math.trunc(hours * 60) * 60_000).toISOString()
    : null;
  return { started, ended };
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

/** Episodes-per-month counts (newest last) over the trailing `months`, for the
 *  frequency summary. Month key = YYYY-MM of started_at (local). */
export function episodesPerMonth(
  episodes: EpisodeItem[],
  months = 6,
): { month: string; count: number }[] {
  const now = new Date();
  const out: { month: string; count: number }[] = [];
  for (let i = months - 1; i >= 0; i--) {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    out.push({ month: key, count: 0 });
  }
  const index = new Map(out.map((o, i) => [o.month, i]));
  for (const e of episodes) {
    const d = new Date(e.started_at);
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    const i = index.get(key);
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
