import { parseNumber } from "./utils";
// Shared workout math + labels — the ONE place these live (per "one concept, one
// helper"). Mirrored by the Android Kotlin helpers in ExerciseScreen.kt. Volume / e1RM /
// PRs / calories are computed client-side over the decrypted diary, never stored.

import type {
  ExerciseCatalogItem,
  MeasurementType,
  RoutePoint,
  SetType,
  WorkoutExercise,
  WorkoutRoutine,
  WorkoutSession,
  WorkoutSet,
} from "./types";

// The session's Tier-1 payload optionally carries `duration_min` (a retrospective log's
// stated length — no migration; the payload is JSON). `WorkoutSession` lives in types.ts,
// so the optional key is augmented in here alongside the math that reads it.
declare module "./types" {
  interface WorkoutSession {
    /** Optional logged duration in minutes (Tier-1 payload key; retrospective sessions). */
    duration_min?: number | null;
  }
}

// Which set fields are meaningful for each measurement type — drives the logging form
// and the analytics. weight/reps for lifts; distance/duration for cardio; etc.
export const SET_FIELDS: Record<MeasurementType, (keyof WorkoutSet)[]> = {
  weight_reps: ["weight", "reps"],
  weighted_bodyweight: ["weight", "reps"],
  assisted_bodyweight: ["weight", "reps"],
  bodyweight_reps: ["reps"],
  reps_only: ["reps"],
  duration: ["duration_seconds"],
  distance_duration: ["distance_m", "duration_seconds"],
};

export const MEASUREMENT_LABELS: Record<MeasurementType, string> = {
  weight_reps: "Weight & reps",
  weighted_bodyweight: "Added weight & reps",
  assisted_bodyweight: "Assisted (− weight) & reps",
  bodyweight_reps: "Reps (bodyweight)",
  reps_only: "Reps",
  duration: "Duration",
  distance_duration: "Distance & duration",
};

export function isStrength(mt: MeasurementType): boolean {
  return mt === "weight_reps" || mt === "weighted_bodyweight" || mt === "assisted_bodyweight";
}

export function usesReps(mt: MeasurementType): boolean {
  return SET_FIELDS[mt].includes("reps");
}

// Activity types (coarse session grouping) → friendly labels for the picker + breakdown.
// TWIN: Android `ui/ExerciseScreen.kt` `ACTIVITY_OPTIONS` — keep the keys identical.
export const ACTIVITY_LABELS: Record<string, string> = {
  strength_training: "Strength / resistance",
  bodyweight: "Bodyweight / calisthenics",
  crossfit: "CrossFit / WOD",
  functional: "Functional",
  hiit: "HIIT",
  cardio: "Cardio / aerobic",
  running: "Running",
  walking: "Walking",
  cycling: "Cycling",
  swimming: "Swimming",
  rowing: "Rowing",
  yoga: "Yoga",
  pilates: "Pilates",
  stretching: "Stretching",
  mobility: "Mobility",
  mixed: "Mixed",
  sport: "Sport",
  other: "Other",
};

export const ACTIVITY_TYPES = Object.keys(ACTIVITY_LABELS);

export function activityLabel(t: string): string {
  if (t === "strength") return "Strength";
  return ACTIVITY_LABELS[t] ?? t.replace(/_/g, " ");
}

// --- exercise "views" (the nav hub sub-pages) ------------------------------
// The Exercise feature is a nav hub with an Overview + four type views. Every activity_type
// maps to exactly ONE view so a session/routine appears on a single sub-page; Overview spans
// all. TWIN: Android `ui/ExerciseScreen.kt` `activityView`/`EXERCISE_VIEWS` — keep the mapping
// identical (it covers both the web + backend activity vocabularies, plus an "else" fallback).
export type ExerciseView = "overview" | "strength" | "cardio" | "classes" | "sport";

export const EXERCISE_VIEWS: { key: ExerciseView; label: string }[] = [
  { key: "overview", label: "Overview" },
  { key: "strength", label: "Strength" },
  { key: "cardio", label: "Cardio" },
  { key: "classes", label: "Classes" },
  { key: "sport", label: "Sport & other" },
];

const CARDIO_ACTIVITIES = new Set([
  "cardio", "running", "walking", "cycling", "swimming", "rowing", "hiit",
]);
const CLASS_ACTIVITIES = new Set(["yoga", "pilates", "stretching", "mobility"]);
const SPORT_ACTIVITIES = new Set(["sport", "mixed", "other"]);

/** Which type view a session/routine's activity_type belongs to. Everything not clearly
 *  cardio / class / sport falls to "strength" (the resistance + catch-all view). */
export function activityView(activityType: string | null | undefined): Exclude<ExerciseView, "overview"> {
  const t = (activityType ?? "").toLowerCase();
  if (CARDIO_ACTIVITIES.has(t)) return "cardio";
  if (CLASS_ACTIVITIES.has(t)) return "classes";
  if (SPORT_ACTIVITIES.has(t)) return "sport";
  return "strength";
}

/** Why a workout or routine cannot be saved yet, or null when it can. A duration alone is enough
 *  outside the strength view. TWIN: Android ui/WorkoutSaveRequirement.kt ↔ iOS
 *  UI/WorkoutSaveRequirement.swift — same reasons in the same order. */
export function workoutSaveRequirement(
  activity: string,
  durationSeconds: number | null,
  setCounts: number[],
  routine = false,
): string | null {
  if (setCounts.length > 0) {
    return setCounts.every((n) => n > 0) ? null : "Add at least one set to each exercise.";
  }
  if (routine || activityView(activity) === "strength") return "Add an exercise with at least one set.";
  if ((durationSeconds ?? 0) > 0) return null;
  return "Enter a duration greater than zero or add an exercise with a set.";
}

/** A sensible default activity_type to pre-fill the logger with, given the current view. */
export function defaultActivityForView(view: ExerciseView): string {
  switch (view) {
    case "cardio":
      return "cardio";
    case "classes":
      return "yoga";
    case "sport":
      return "sport";
    default: // strength + overview
      return "strength_training";
  }
}

export const SET_TYPE_LABELS: Record<SetType, string> = {
  warmup: "Warm-up",
  working: "Working",
  drop: "Drop",
  failure: "Failure",
  amrap: "AMRAP",
};

export const SET_TYPE_SHORT: Record<SetType, string> = {
  warmup: "W",
  working: "•",
  drop: "D",
  failure: "F",
  amrap: "A",
};

// A set counts toward volume / PRs / e1RM only if it's a completed working-type set
// (warm-ups and incomplete sets are excluded by default, like Hevy/Strong).
export function isCountedSet(s: WorkoutSet): boolean {
  return s.completed && s.set_type !== "warmup";
}

// Volume = Σ weight×reps over counted strength sets.
export function setVolume(s: WorkoutSet): number {
  if (!isCountedSet(s)) return 0;
  const w = s.weight ?? 0;
  const r = s.reps ?? 0;
  return w > 0 && r > 0 ? w * r : 0;
}

export function exerciseVolume(ex: WorkoutExercise): number {
  return ex.sets.reduce((t, s) => t + setVolume(s), 0);
}

export function sessionVolume(ws: WorkoutSession): number {
  return ws.exercises.reduce((t, ex) => t + exerciseVolume(ex), 0);
}

/**
 * Volume (Σ weight×reps of counted sets) attributed to each PRIMARY muscle, summed across
 * sessions. Maps each exercise to its catalog item (by id, else name) for its muscles.
 * Twin: Android `ui/ExerciseScreen.kt` volumeByMuscle.
 */
export function volumeByMuscle(
  sessions: WorkoutSession[],
  catalog: ExerciseCatalogItem[],
): { muscle: string; volume: number }[] {
  const byId = new Map(catalog.map((c) => [c.id, c]));
  const byName = new Map(catalog.map((c) => [c.name.toLowerCase(), c]));
  const totals = new Map<string, number>();
  for (const s of sessions) {
    for (const ex of s.exercises) {
      const vol = exerciseVolume(ex);
      if (vol <= 0) continue;
      const item = (ex.catalog_item_id && byId.get(ex.catalog_item_id)) || byName.get(ex.name.toLowerCase());
      for (const m of item?.primary_muscles ?? []) totals.set(m, (totals.get(m) ?? 0) + vol);
    }
  }
  return [...totals.entries()]
    .map(([muscle, volume]) => ({ muscle, volume }))
    .sort((a, b) => b.volume - a.volume);
}

export function countedSetCount(ws: WorkoutSession): number {
  return ws.exercises.reduce((t, ex) => t + ex.sets.filter(isCountedSet).length, 0);
}

// Estimated 1-rep max. Epley by default; Brzycki optional. Reps above ~12 make these
// unreliable, so we cap the inputs and flag elsewhere.
export function estimate1RM(weight: number, reps: number, formula: "epley" | "brzycki" = "epley"): number {
  if (weight <= 0 || reps <= 0) return 0;
  if (reps === 1) return weight;
  const r = Math.min(reps, 12);
  if (formula === "brzycki") return weight * (36 / (37 - r));
  return weight * (1 + r / 30);
}

export function bestE1RM(ws: WorkoutSession, exerciseName: string): number {
  let best = 0;
  for (const ex of ws.exercises) {
    if (ex.name !== exerciseName) continue;
    for (const s of ex.sets) {
      if (!isCountedSet(s) || !s.weight || !s.reps) continue;
      best = Math.max(best, estimate1RM(s.weight, s.reps));
    }
  }
  return best;
}

// MET calorie estimate: kcal = MET × 3.5 × kg / 200 × minutes. Body weight from the
// person's latest weight reading (fallback flagged approximate by the caller).
export function metCalories(met: number, weightKg: number, minutes: number): number {
  if (met <= 0 || weightKg <= 0 || minutes <= 0) return 0;
  return (met * 3.5 * weightKg) / 200 * minutes;
}

/**
 * Exact session seconds: supplied route moving_seconds (zero included) → Strava
 * duration_min (zero included) → positive span → positive duration_min → completed sets.
 * TWIN: Android ExerciseScreen.kt / iOS ExerciseCards.swift sessionDurationSecondsK;
 * the report's duration_seconds in app/services/report_share.py mirrors this precedence.
 * Naive timestamps are UTC; each instant is truncated to whole milliseconds before subtraction.
 * The minutes-to-seconds conversion is normalised to whole milliseconds.
 */
export function sessionDurationSeconds(ws: WorkoutSession): number {
  if (ws.moving_seconds != null && Number.isFinite(ws.moving_seconds) && ws.moving_seconds >= 0) {
    return ws.moving_seconds;
  }
  const explicit = ws.duration_min == null || ws.duration_min < 0
    ? NaN : Math.round(ws.duration_min * 60000) / 1000;
  if (ws.source === "strava" && Number.isFinite(explicit) && explicit >= 0) return explicit;
  const span = sessionElapsedSeconds(ws);
  if (span > 0) return span;
  if (Number.isFinite(explicit) && explicit > 0) return explicit;
  let seconds = 0;
  for (const ex of ws.exercises) {
    for (const s of ex.sets) {
      if (s.completed && s.duration_seconds != null && Number.isFinite(s.duration_seconds) && s.duration_seconds > 0) {
        seconds += s.duration_seconds;
      }
    }
  }
  return Number.isFinite(seconds) ? seconds : 0;
}

/** An instant in epoch milliseconds; a naive timestamp (no `Z`, no offset) is UTC, never device-local. */
function utcMillis(value: string): number {
  return Date.parse(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}Z`);
}

/** The started→ended wall-clock span in seconds (naive timestamps are UTC), or 0 when absent,
 *  unparseable or not positive. Every "Elapsed" label and the span step of
 *  `sessionDurationSeconds` use this, so no surface reads a span in the device's zone. */
export function sessionElapsedSeconds(ws: Pick<WorkoutSession, "started_at" | "ended_at">): number {
  if (!ws.started_at || !ws.ended_at) return 0;
  const seconds = (utcMillis(ws.ended_at) - utcMillis(ws.started_at)) / 1000;
  return Number.isFinite(seconds) && seconds > 0 ? seconds : 0;
}

export function sessionDurationMinutes(ws: WorkoutSession): number {
  return sessionDurationSeconds(ws) / 60;
}

// TWIN: Android ExerciseScreen.kt / iOS ExerciseCards.swift movingTimeLabel.
export function movingTimeLabel(source: string, durationMin: number | null | undefined): string {
  return source === "strava" && durationMin != null && Number.isFinite(durationMin * 60) && durationMin >= 0
    ? "Moving"
    : "Moving (estimated)";
}

// Set-level distances win; a GPS-imported/recorded session usually carries ONLY the
// Tier-0 route summary (total_distance_m), so fall back to it — else imported runs
// read "—" everywhere. (TWIN: Android/iOS sessionDistanceM — same precedence.)
export function sessionDistanceM(ws: WorkoutSession): number {
  let m = 0;
  for (const ex of ws.exercises) {
    for (const s of ex.sets) {
      if (s.completed && s.distance_m) m += s.distance_m;
    }
  }
  if (m > 0) return m;
  return ws.total_distance_m ?? 0;
}

// --- formatting ---

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return "—";
  seconds = Math.round(seconds);
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return s > 0 ? `${m}m ${s}s` : `${m}m`;
  return `${s}s`;
}

export function formatDistance(meters: number | null | undefined): string {
  if (!meters || meters <= 0) return "—";
  return meters >= 1000 ? `${(meters / 1000).toFixed(2)} km` : `${Math.round(meters)} m`;
}

// Pace as min/km from distance(m) + duration(s). Round TOTAL seconds before splitting
// minutes so a 539.5 s/km pace reads "9:00", never ":60" (twin: Android formatPaceW).
export function formatPace(meters: number, seconds: number): string {
  if (meters <= 0 || seconds <= 0) return "—";
  const secPerKm = Math.round(seconds / (meters / 1000));
  const m = Math.floor(secPerKm / 60);
  const s = secPerKm % 60;
  return `${m}:${s.toString().padStart(2, "0")} /km`;
}

export function rpeToRir(rpe: number): number {
  return Math.max(0, Math.round(10 - rpe));
}
export function rirToRpe(rir: number): number {
  return Math.max(0, 10 - rir);
}

// --- Heart-rate zones (TWIN with Android ui/ExerciseScreen.kt — keep byte-for-byte) ---------
// Five zones as fractions of heart-rate reserve (Karvonen) when a resting HR is known, else of
// max HR. Bounds/labels are the common 50/60/70/80/90% breakpoints.
export interface HrZoneDef {
  zone: number;
  name: string;
  lo: number;
  hi: number;
}
export const HR_ZONES: HrZoneDef[] = [
  { zone: 1, name: "Recovery", lo: 0.5, hi: 0.6 },
  { zone: 2, name: "Easy", lo: 0.6, hi: 0.7 },
  { zone: 3, name: "Aerobic", lo: 0.7, hi: 0.8 },
  { zone: 4, name: "Threshold", lo: 0.8, hi: 0.9 },
  { zone: 5, name: "Maximal", lo: 0.9, hi: 1.0 },
];

/** Resolve a person's max HR: an explicit override wins, else the age-based 220−age (needs a
 *  birth year). Returns null when neither is available. */
export function resolveMaxHr(
  override: number | null | undefined,
  birthYear: number | null | undefined,
  currentYear: number,
): number | null {
  if (override && override > 0) return override;
  if (birthYear && birthYear > 1900 && birthYear < currentYear) return 220 - (currentYear - birthYear);
  return null;
}

export interface HrZoneBound {
  zone: number;
  name: string;
  low: number;
  high: number;
}
/** Absolute bpm bounds per zone. Karvonen (reserve) when a valid resting HR is given, else a
 *  plain fraction of max HR (resting treated as 0). */
export function hrZoneBounds(maxHr: number, restingHr?: number | null): HrZoneBound[] {
  const rest = restingHr && restingHr > 0 && restingHr < maxHr ? restingHr : 0;
  const reserve = maxHr - rest;
  return HR_ZONES.map((z) => ({
    zone: z.zone,
    name: z.name,
    low: Math.round(rest + z.lo * reserve),
    high: Math.round(rest + z.hi * reserve),
  }));
}

/** The zone (1–5) a bpm falls in, or 0 when below zone 1. */
export function zoneForBpm(bpm: number, bounds: HrZoneBound[]): number {
  for (let i = bounds.length - 1; i >= 0; i--) {
    if (bpm >= bounds[i].low) return bounds[i].zone;
  }
  return 0;
}

/** Count of values per zone [z1..z5]; values below zone 1 are ignored. */
export function zoneDistribution(values: number[], bounds: HrZoneBound[]): number[] {
  const out = [0, 0, 0, 0, 0];
  for (const v of values) {
    const z = zoneForBpm(v, bounds);
    if (z >= 1 && z <= 5) out[z - 1] += 1;
  }
  return out;
}

// ISO date helpers (kept here so the page + card share them). These MUST do all arithmetic in
// UTC: parsing local-midnight (`new Date(iso + "T00:00:00")`) and formatting via toISOString (UTC)
// mixes calendars, so under a positive-offset timezone (UTC+, i.e. most of the world) addDays()
// failed to advance — `addDays("2026-07-04", 1)` returned "2026-07-04" — which hangs any
// `for (d=start; d<=end; d=addDays(d,1))` loop (e.g. TrainingCalendarCard) in an infinite loop.
// Parsing "…T00:00:00Z" + setUTCDate/getUTCDay keeps it timezone-independent, matching the Android
// twin (java.time.LocalDate in ui/ExerciseScreen.kt, which was already correct).
export function addDays(iso: string, n: number): string {
  const d = new Date(iso + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

export function startOfWeek(iso: string): string {
  const d = new Date(iso + "T00:00:00Z");
  const day = (d.getUTCDay() + 6) % 7; // Monday = 0
  d.setUTCDate(d.getUTCDate() - day);
  return d.toISOString().slice(0, 10);
}

// WHO active-minutes weighting: vigorous (MET ≥ 6) counts double.
export function activeMinutes(ws: WorkoutSession, vigorous: boolean): number {
  const mins = sessionDurationMinutes(ws);
  return vigorous ? mins * 2 : mins;
}

// Turn a routine template into editor exercises (targets become starting values, nothing
// completed yet). Used by "Start routine".
export function routineToExercises(r: WorkoutRoutine): WorkoutExercise[] {
  return r.exercises.map((ex) => ({
    catalog_item_id: ex.catalog_item_id,
    name: ex.name,
    measurement_type: ex.measurement_type,
    superset_group: ex.superset_group,
    rest_seconds: ex.rest_seconds,
    note: null,
    sets: ex.sets.map((s) => ({
      set_type: s.set_type,
      completed: false,
      weight: s.weight ?? null,
      reps: s.reps ?? null,
      distance_m: s.distance_m ?? null,
      duration_seconds: s.duration_seconds ?? null,
      rpe: null,
      rir: null,
      note: null,
    })),
  }));
}

// Clone a prior session's structure for a fresh log (values kept as a starting point, all
// sets marked not-done). Used by "Repeat last workout".
export function sessionToExercises(s: WorkoutSession): WorkoutExercise[] {
  return s.exercises.map((ex) => ({
    catalog_item_id: ex.catalog_item_id,
    name: ex.name,
    measurement_type: ex.measurement_type,
    superset_group: ex.superset_group,
    rest_seconds: ex.rest_seconds,
    note: ex.note,
    sets: ex.sets.map((st) => ({ ...st, id: undefined, completed: false })),
  }));
}

export function emptySet(setType: SetType = "working"): WorkoutSet {
  return {
    set_type: setType,
    completed: true,
    weight: null,
    reps: null,
    distance_m: null,
    duration_seconds: null,
    rpe: null,
    rir: null,
    note: null,
  };
}

// --- Per-exercise progression + personal records ----------------------------------
// nouta-style "see exactly how you've progressed": pick an exercise, watch its top set /
// estimated-1RM climb, and read your PRs. All computed over the decrypted sessions, never
// stored. Mirrored in Android ExerciseScreen.kt — keep both in sync.

const round1 = (v: number) => Math.round(v * 10) / 10;

/** Distinct exercise names across these sessions, alphabetical. */
export function exerciseNames(sessions: WorkoutSession[]): string[] {
  const seen = new Set<string>();
  for (const s of sessions) for (const ex of s.exercises) {
    const n = ex.name?.trim();
    if (n) seen.add(n);
  }
  return [...seen].sort((a, b) => a.localeCompare(b));
}

export interface ExerciseProgressPoint {
  date: string; // session date (YYYY-MM-DD)
  e1rm: number; // best estimated 1RM that session
  topWeight: number; // heaviest counted set
  volume: number; // total counted volume for the exercise that session
  topReps: number; // most reps in a counted set
}

/** Per-session progression for one exercise, oldest-first (sessions without it skipped). */
export function exerciseProgression(
  sessions: WorkoutSession[],
  name: string,
): ExerciseProgressPoint[] {
  const pts: ExerciseProgressPoint[] = [];
  for (const s of [...sessions].sort((a, b) => a.performed_on.localeCompare(b.performed_on))) {
    let e1rm = 0;
    let topWeight = 0;
    let volume = 0;
    let topReps = 0;
    let found = false;
    for (const ex of s.exercises) {
      if (ex.name !== name) continue;
      for (const st of ex.sets) {
        if (!isCountedSet(st)) continue;
        found = true;
        volume += setVolume(st);
        if (st.weight && st.weight > topWeight) topWeight = st.weight;
        if (st.reps && st.reps > topReps) topReps = st.reps;
        if (st.weight && st.reps) e1rm = Math.max(e1rm, estimate1RM(st.weight, st.reps));
      }
    }
    if (found) pts.push({ date: s.performed_on, e1rm: round1(e1rm), topWeight, volume, topReps });
  }
  return pts;
}

/**
 * The progress-trend chip's comparison baseline: the closest point at least
 * 30 days older than the latest one, falling back to the earliest point. Undefined only
 * when there's no history at all — never the first-ever log alone, which made every long
 * history read "up". TWIN: Android `ui/ExerciseScreen.kt` progressTrendBaseline.
 */
export function progressTrendBaseline<T extends { date: string }>(points: T[]): T | undefined {
  const latest = points[points.length - 1];
  if (!latest) return undefined;
  const cutoff = addDays(latest.date, -30);
  const older = points.slice(0, -1).filter((p) => p.date <= cutoff);
  return older.length > 0 ? older[older.length - 1] : points[0];
}

export interface ExercisePRs {
  bestWeight: number;
  bestWeightReps: number;
  bestE1RM: number;
  bestVolume: number; // best single-session volume for the exercise
  bestReps: number;
  bestRepsWeight: number;
  hasWeight: boolean;
}

/** All-time (over the given sessions) personal records for one exercise. */
export function exercisePRs(sessions: WorkoutSession[], name: string): ExercisePRs {
  let bestWeight = 0;
  let bestWeightReps = 0;
  let bestE1RM = 0;
  let bestVolume = 0;
  let bestReps = 0;
  let bestRepsWeight = 0;
  let hasWeight = false;
  for (const s of sessions) {
    let sessionVol = 0;
    for (const ex of s.exercises) {
      if (ex.name !== name) continue;
      for (const st of ex.sets) {
        if (!isCountedSet(st)) continue;
        sessionVol += setVolume(st);
        if (st.weight && st.weight > 0) {
          hasWeight = true;
          if (st.weight > bestWeight) {
            bestWeight = st.weight;
            bestWeightReps = st.reps ?? 0;
          }
          if (st.reps) bestE1RM = Math.max(bestE1RM, estimate1RM(st.weight, st.reps));
        }
        if (st.reps && st.reps > bestReps) {
          bestReps = st.reps;
          bestRepsWeight = st.weight ?? 0;
        }
      }
    }
    if (sessionVol > bestVolume) bestVolume = sessionVol;
  }
  return {
    bestWeight,
    bestWeightReps,
    bestE1RM: round1(bestE1RM),
    bestVolume,
    bestReps,
    bestRepsWeight,
    hasWeight,
  };
}

/**
 * PR badges a just-logged (completed) set earns vs the exercise's PRIOR bests — a quiet,
 * factual "you beat your record" marker (never confetti). Pass `prior` = exercisePRs over
 * the sessions BEFORE this one; a dimension only badges when prior data exists, so a
 * first-ever set isn't spuriously flagged. Twin: Android ui/ExerciseScreen.kt setPrBadges.
 */
export function setPRBadges(s: WorkoutSet, prior: ExercisePRs): string[] {
  if (!isCountedSet(s)) return [];
  const w = s.weight ?? 0;
  const r = s.reps ?? 0;
  const badges: string[] = [];
  if (prior.hasWeight && w > 0) {
    if (w > prior.bestWeight) badges.push("Weight PR");
    if (r > 0 && estimate1RM(w, r) > prior.bestE1RM) badges.push("e1RM PR");
  }
  if (prior.bestReps > 0 && r > prior.bestReps) badges.push("Rep PR");
  return badges;
}

/**
 * Total PR badges a saved session earned vs each exercise's bests BEFORE it (strictly
 * earlier `performed_on` days, never itself) — the "Recent workouts" feed's PR-count badge.
 * TWIN: Android `ui/ExerciseScreen.kt` sessionPrCount.
 */
export function sessionPrCount(session: WorkoutSession, history: WorkoutSession[]): number {
  const prior = history.filter((p) => p.id !== session.id && p.performed_on < session.performed_on);
  let n = 0;
  for (const ex of session.exercises) {
    const bests = exercisePRs(prior, ex.name);
    for (const s of ex.sets) n += setPRBadges(s, bests).length;
  }
  return n;
}

// --- GPS route (cardio: running / cycling / walking) ----------------------
// Client-side geo math over a decrypted track. The server computes + stores the same
// summary (Tier-0) on write; these recompute for rendering (elevation profile, splits) and
// as a fallback. Twin: Android `ui/ExerciseScreen.kt` (haversineM / routeDistanceM /
// cumulativeDistances / elevationStats / routeSplits) — keep both in sync.

export function haversineM(a: RoutePoint, b: RoutePoint): number {
  const R = 6371000;
  const toRad = Math.PI / 180;
  const dLat = (b.lat - a.lat) * toRad;
  const dLng = (b.lng - a.lng) * toRad;
  const la1 = a.lat * toRad;
  const la2 = b.lat * toRad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(la1) * Math.cos(la2) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(h)));
}

export function routeDistanceM(pts: RoutePoint[]): number {
  let d = 0;
  for (let i = 1; i < pts.length; i++) d += haversineM(pts[i - 1], pts[i]);
  return d;
}

/** Cumulative distance (m) at each point — X axis for the elevation profile + splits. */
export function cumulativeDistances(pts: RoutePoint[]): number[] {
  const out: number[] = pts.length ? [0] : [];
  for (let i = 1; i < pts.length; i++) out.push(out[i - 1] + haversineM(pts[i - 1], pts[i]));
  return out;
}

/** Elevation gain/loss (hysteresis-thresholded like the server) + min/max, in metres. */
export function elevationStats(pts: RoutePoint[]): {
  gain: number;
  loss: number;
  min: number | null;
  max: number | null;
} {
  const threshold = 2;
  let gain = 0;
  let loss = 0;
  let min: number | null = null;
  let max: number | null = null;
  let prev: number | null = null;
  for (const p of pts) {
    const e = p.ele;
    if (e == null) continue;
    min = min == null ? e : Math.min(min, e);
    max = max == null ? e : Math.max(max, e);
    if (prev == null) prev = e;
    else if (e - prev >= threshold) {
      gain += e - prev;
      prev = e;
    } else if (prev - e >= threshold) {
      loss += prev - e;
      prev = e;
    }
  }
  return { gain: Math.round(gain), loss: Math.round(loss), min, max };
}

export interface RouteSplit {
  km: number; // 1-based split index (per `unitM`)
  distanceM: number; // actual distance of this split (last may be partial)
  seconds: number; // moving/elapsed time across the split
  pace: string; // min/km formatted
}

/** Per-kilometre (or `unitM`) splits with pace — Strava's splits table. Uses point
 *  timestamps; a split with no timing shows "—". */
export function routeSplits(pts: RoutePoint[], unitM = 1000): RouteSplit[] {
  if (pts.length < 2) return [];
  const splits: RouteSplit[] = [];
  let acc = 0;
  let segDist = 0;
  let segSecs = 0;
  let idx = 1;
  for (let i = 1; i < pts.length; i++) {
    const d = haversineM(pts[i - 1], pts[i]);
    const t0 = pts[i - 1].t;
    const t1 = pts[i].t;
    const dt = t0 != null && t1 != null && t1 > t0 ? t1 - t0 : 0;
    segDist += d;
    segSecs += dt;
    acc += d;
    if (acc >= unitM * idx) {
      splits.push({
        km: idx,
        distanceM: segDist,
        seconds: segSecs,
        pace: segSecs > 0 ? formatPace(segDist, segSecs) : "—",
      });
      segDist = 0;
      segSecs = 0;
      idx++;
    }
  }
  if (segDist > 5) {
    splits.push({
      km: idx,
      distanceM: segDist,
      seconds: segSecs,
      pace: segSecs > 0 ? formatPace(segDist, segSecs) : "—",
    });
  }
  return splits;
}

// --- plate calculator (barbell loading) -----------------------------------
// Standard kg plates, largest first. Twin: Android `ui/ExerciseScreen.kt` platesPerSide.
export const KG_PLATES = [25, 20, 15, 10, 5, 2.5, 1.25];

/**
 * Plates to load on EACH side of a barbell for a target total weight, greedily from the
 * largest plate. Returns the chosen plates and any unreachable remainder (per side).
 */
export function platesPerSide(total: number, bar = 20, plates = KG_PLATES): {
  perSide: { plate: number; count: number }[];
  remainder: number;
} {
  let side = Math.max(0, (total - bar) / 2);
  const perSide: { plate: number; count: number }[] = [];
  for (const p of plates) {
    const count = Math.floor(side / p);
    if (count > 0) {
      perSide.push({ plate: p, count });
      side = Math.round((side - count * p) * 100) / 100;
    }
  }
  return { perSide, remainder: side };
}

// Standard lb plates, largest first (imperial gyms). TWIN: Android `ui/ExerciseScreen.kt`
// LB_PLATES / plateBreakdown / warmupLadder — keep the plate sets + bar weights identical.
export const LB_PLATES = [45, 35, 25, 10, 5, 2.5];

export interface PlateBreakdown {
  unit: "kg" | "lb"; // the unit `bar`, `perSide` and `remainder` are expressed in
  bar: number; // 20 kg or 45 lb
  perSide: { plate: number; count: number }[];
  remainder: number; // per-side weight not loadable with standard plates
}

/**
 * Unit-system-aware barbell loading for a canonical-kg target: metric loads a 20 kg bar
 * from [25,20,15,10,5,2.5,1.25] kg plates; imperial converts to lb and loads a 45 lb bar
 * from [45,35,25,10,5,2.5] lb plates (all math in lb). The target is snapped to the
 * display grid (0.5 lb / 0.25 kg — the same grid `kgToDisplay` rounds to) BEFORE the
 * greedy loop, so a stored kg value that round-trips fractionally below an entered lb
 * weight (225 lb → 102.058 kg → 224.99938 lb) still loads exactly (2×45/side, not
 * 45+35+10). Canonical across clients — keep the Android twin identical.
 */
export function plateBreakdown(targetKg: number, system: UnitSystem): PlateBreakdown {
  if (system === "imperial") {
    const lb = Math.round(kgToLb(targetKg) * 2) / 2; // snap to the 0.5 lb display grid
    const { perSide, remainder } = platesPerSide(lb, 45, LB_PLATES);
    return { unit: "lb", bar: 45, perSide, remainder };
  }
  const kg = Math.round(targetKg * 4) / 4; // snap to the 0.25 kg display grid
  const { perSide, remainder } = platesPerSide(kg, 20, KG_PLATES);
  return { unit: "kg", bar: 20, perSide, remainder };
}

export interface WarmupStep {
  weightKg: number; // canonical kg (display-convert at the edge like any weight)
  reps: number;
}

/**
 * Warm-up ladder toward a working weight: bar×10, then 40%×8, 60%×5, 80%×3 of the working
 * weight (bar included), each rounded to the smallest plate step (2.5 kg / 5 lb); steps at
 * or below the bar, or at or above the working weight, are dropped. Inserted as
 * `set_type:"warmup"`, uncompleted rows above the working sets.
 */
export function warmupLadder(workingKg: number, system: UnitSystem): WarmupStep[] {
  if (workingKg <= 0) return [];
  const imperial = system === "imperial";
  const bar = imperial ? 45 : 20;
  const step = imperial ? 5 : 2.5;
  const work = imperial ? kgToLb(workingKg) : workingKg;
  const toKg = (w: number) => (imperial ? Math.round(lbToKg(w) * 1000) / 1000 : w);
  const out: WarmupStep[] = [];
  if (bar < work) out.push({ weightKg: toKg(bar), reps: 10 });
  for (const [frac, reps] of [
    [0.4, 8],
    [0.6, 5],
    [0.8, 3],
  ] as const) {
    const w = Math.round((work * frac) / step) * step;
    if (w <= bar || w >= work) continue;
    out.push({ weightKg: toKg(w), reps });
  }
  return out;
}

// --- unit system (kg ↔ lb — weights are stored canonical kg; units are display-only) ----
// TWIN: Android `ui/ExerciseScreen.kt` KG_PER_LB / kgToDisplay / displayToKg /
// weightUnitLabel / formatWeight — keep byte-for-byte.
export type UnitSystem = "metric" | "imperial";
export const KG_PER_LB = 0.45359237;

export function kgToLb(kg: number): number {
  return kg / KG_PER_LB;
}
export function lbToKg(lb: number): number {
  return lb * KG_PER_LB;
}

/** Canonical kg → the display number: imperial shows lb rounded to 0.5, metric kg to 0.25. */
export function kgToDisplay(kg: number, system: UnitSystem): number {
  if (system === "imperial") return Math.round(kgToLb(kg) * 2) / 2;
  return Math.round(kg * 4) / 4;
}

/** TWIN: Android / iOS `displayWeightToKg`. Keep entered kg exact; round only converted lb to 3 dp. */
export function displayToKg(value: number, system: UnitSystem): number {
  return system === "imperial" ? Math.round(lbToKg(value) * 1000) / 1000 : value;
}

export function weightUnitLabel(system: UnitSystem): "kg" | "lb" {
  return system === "imperial" ? "lb" : "kg";
}

export function formatWeight(kg: number, system: UnitSystem): string {
  return `${kgToDisplay(kg, system).toLocaleString()} ${weightUnitLabel(system)}`;
}

// --- weekly-goal streak (consistency headline) ------------------------------------------
/**
 * Consecutive ISO weeks (Mon-based) with ≥ `weeklyTarget` sessions, counting back from the
 * current week if it already meets target, else from last week (an in-progress week never
 * "breaks" the streak). TWIN: Android `ui/ExerciseScreen.kt` weeklyGoalStreak.
 */
export function weeklyGoalStreak(
  sessions: WorkoutSession[],
  weeklyTarget: number,
  todayIso: string,
): number {
  const target = weeklyTarget > 0 ? weeklyTarget : 3;
  const perWeek = new Map<string, number>();
  for (const s of sessions) {
    const wk = startOfWeek(s.performed_on);
    perWeek.set(wk, (perWeek.get(wk) ?? 0) + 1);
  }
  let week = startOfWeek(todayIso);
  if ((perWeek.get(week) ?? 0) < target) week = addDays(week, -7);
  let streak = 0;
  while ((perWeek.get(week) ?? 0) >= target) {
    streak++;
    week = addDays(week, -7);
  }
  return streak;
}

// --- session load + acute:chronic workload ratio (ACWR) ---------------------------------
// sRPE training load: session minutes × session RPE. TWIN: Android `ui/ExerciseScreen.kt`
// avgSessionRpe / sessionLoad / acwr / acwrLabel — keep the numbers + labels identical.

/** Mean RPE of the session's completed working/failure/amrap sets; fallback 6 when unrated. */
export function avgSessionRpe(ws: WorkoutSession): number {
  const rpes: number[] = [];
  for (const ex of ws.exercises) {
    for (const s of ex.sets) {
      if (
        s.completed &&
        (s.set_type === "working" || s.set_type === "failure" || s.set_type === "amrap") &&
        s.rpe != null &&
        s.rpe > 0
      ) {
        rpes.push(s.rpe);
      }
    }
  }
  if (rpes.length === 0) return 6;
  return rpes.reduce((a, b) => a + b, 0) / rpes.length;
}

/** sRPE load = exact duration (min) × avg RPE; 0 when no duration.
 * TWIN: Android/iOS sessionLoad. */
export function sessionLoad(ws: WorkoutSession): number {
  const mins = sessionDurationMinutes(ws);
  return mins > 0 ? mins * avgSessionRpe(ws) : 0;
}

export interface AcwrResult {
  acute: number; // Σ load, last 7 days
  chronic: number; // Σ load last 28 days / 4 (per-week baseline)
  ratio: number | null; // acute/chronic, null when chronic < 1
  building: boolean; // < 21 days of history — show "Building your baseline"
}

/** Acute (7-day) vs chronic (28-day/4) sRPE load, anchored on `todayIso`. */
export function acwr(sessions: WorkoutSession[], todayIso: string): AcwrResult {
  const acuteStart = addDays(todayIso, -6);
  const chronicStart = addDays(todayIso, -27);
  let acute = 0;
  let chronicSum = 0;
  let earliest: string | null = null;
  for (const s of sessions) {
    const d = s.performed_on;
    if (earliest === null || d < earliest) earliest = d;
    if (d > todayIso || d < chronicStart) continue;
    const load = sessionLoad(s);
    chronicSum += load;
    if (d >= acuteStart) acute += load;
  }
  const chronic = chronicSum / 4;
  const building = earliest === null || earliest > addDays(todayIso, -20);
  const ratio = chronic < 1 ? null : Math.round((acute / chronic) * 100) / 100;
  return { acute: Math.round(acute), chronic: Math.round(chronic), ratio, building };
}

/** Plain-language sentence for an ACWR ratio (null / building → the baseline line). */
export function acwrLabel(ratio: number | null, building: boolean): string {
  if (building || ratio == null) return "Building your baseline";
  if (ratio < 0.8) return "Easy week — load well below your normal";
  if (ratio <= 1.3) return "Productive zone — load matches what you're adapted to";
  if (ratio <= 1.5) return "Ramping fast — watch recovery";
  return "Spike — big jump vs your baseline";
}

// --- double-progression suggestion ------------------------------------------------------
export type ProgressionHint =
  | { kind: "add_weight"; lastWeightKg: number; newWeightKg: number; sets: number; minReps: number }
  | { kind: "add_rep"; lastWeightKg: number; sets: number; minReps: number };

/**
 * Double-progression hint over the LAST session's completed working sets of a weight_reps
 * exercise: all sets at one weight and every set ≥ 8 reps → suggest +2.5 kg (imperial:
 * +5 lb); all at one weight otherwise → add a rep to the last set; mixed weights → null.
 * TWIN: Android `ui/ExerciseScreen.kt` progressionHint.
 */
export function progressionHint(
  lastSets: WorkoutSet[],
  system: UnitSystem,
): ProgressionHint | null {
  const working = lastSets.filter(
    (s) =>
      s.completed &&
      s.set_type === "working" &&
      s.weight != null &&
      s.weight > 0 &&
      s.reps != null &&
      s.reps > 0,
  );
  if (working.length === 0) return null;
  const w = working[0].weight as number;
  if (!working.every((s) => s.weight === w)) return null;
  const minReps = Math.min(...working.map((s) => s.reps as number));
  if (minReps >= 8) {
    const incKg = system === "imperial" ? lbToKg(5) : 2.5;
    return {
      kind: "add_weight",
      lastWeightKg: w,
      newWeightKg: Math.round((w + incKg) * 1000) / 1000,
      sets: working.length,
      minReps,
    };
  }
  return { kind: "add_rep", lastWeightKg: w, sets: working.length, minReps };
}

// --- mm:ss duration entry + unit-aware pace ---------------------------------------------
// TWIN: Android `ui/ExerciseScreen.kt` parseMinSec / formatMinSec / formatPaceIn.

/** Parse "27:35" (mm:ss — seconds may exceed 59, e.g. "1:90"), "1:02:10" (h:mm:ss) or plain
 *  minutes ("27", "27.5") → total seconds; null if invalid. Canonical superset semantics —
 *  keep identical to the Android twin (`parseDurationToSecondsW`). */
export function parseMinSec(text: string): number | null {
  const t = text.trim();
  if (!t) return null;
  const m = /^(\d+):(\d+)(?::(\d+))?$/.exec(t);
  const limit = 2_147_483_647;
  if (m) {
    const parts = m.slice(1).filter((part) => part !== undefined).map(Number);
    const factors = parts.length === 3 ? [3600, 60, 1] : [60, 1];
    let total = 0;
    for (let i = 0; i < parts.length; i++) {
      if (!Number.isSafeInteger(parts[i]) || parts[i] > Math.floor((limit - total) / factors[i])) return null;
      total += parts[i] * factors[i];
    }
    return total;
  }
  const mins = parseNumber(t);
  if (mins == null || mins < 0) return null;
  const seconds = Math.round(mins * 60);
  return Number.isFinite(seconds) && seconds <= limit ? seconds : null;
}

/** A live clock that has run longer than this may have been forgotten, so Finish asks for the real
 *  length instead of saving the clock. TWIN: Android / iOS WorkoutSaveRequirement. */
export const LIVE_CLOCK_CHECK_SECONDS = 3 * 3600;
export const REAL_LENGTH_ERROR = "Enter a time no longer than the clock ran, such as 45 or 1:15.";
export const realLengthPrompt = (elapsedSeconds: number): string =>
  `The clock ran for ${formatDuration(elapsedSeconds)}. How long was the workout?`;

/** A live workout's length: its clock, or past the check the typed length (above zero, at most the
 *  clock); null while that is still to be entered. Two parts read as h:mm: after a clock of over
 *  three hours "3:30" means hours, and a mm:ss reading would save minutes. */
export function liveWorkoutSeconds(elapsedSeconds: number, typed: string): number | null {
  if (elapsedSeconds <= LIVE_CLOCK_CHECK_SECONDS) return elapsedSeconds;
  const seconds = parseMinSec(typed.split(":").length === 2 ? `${typed.trim()}:00` : typed);
  return seconds != null && seconds > 0 && seconds <= elapsedSeconds ? seconds : null;
}

/** What an edit's Duration field opens on: the recorded length the workout's card shows, so a typed
 *  correction replaces it. TWIN: Android / iOS sessionDurationInputW. */
export function sessionDurationInput(ws: WorkoutSession | undefined): string {
  if (!ws) return "";
  const span = ws.source === "strava" && ws.duration_min != null ? 0 : sessionElapsedSeconds(ws);
  if (span > 0) return formatMinSec(span);
  if (ws.duration_min == null) return "";
  return ws.duration_min === 0 ? "0:00" : formatMinSec(Math.round(ws.duration_min * 60));
}

/**
 * The `started_at`/`ended_at` keys for a workout-session save body. Live mode stamps the
 * session's actual run; EDITING an existing session must carry the recorded span through
 * (the backend PUT is a full replace, so an absent key wipes a live-recorded session's
 * duration — the weekly ring / ACWR / feed all lose it); a fresh retrospective log sends
 * neither. A length the person typed (`typedSeconds`) moves the end, because the recorded span is
 * what every surface shows; Strava's own duration already wins over its span, which is kept.
 * Canonical across clients (Android / iOS correctedEndedAt).
 */
export function sessionSpanForSave(
  liveMode: boolean,
  startedAtMs: number | null,
  session: Pick<WorkoutSession, "started_at" | "ended_at" | "source"> | undefined,
  typedSeconds: number | null = null,
  nowMs = Date.now(),
): { started_at?: string | null; ended_at?: string | null } {
  if (liveMode && startedAtMs) {
    return {
      started_at: new Date(startedAtMs).toISOString(),
      ended_at: new Date(typedSeconds != null ? startedAtMs + typedSeconds * 1000 : nowMs).toISOString(),
    };
  }
  if (session?.started_at && typedSeconds != null && typedSeconds > 0 && session.source !== "strava"
    && sessionElapsedSeconds(session) > 0) {
    return {
      started_at: session.started_at,
      ended_at: new Date(utcMillis(session.started_at) + typedSeconds * 1000).toISOString(),
    };
  }
  if (session) return { started_at: session.started_at, ended_at: session.ended_at };
  return {};
}

/** Seconds → "m:ss" for the duration inputs ("" when empty/zero — an input placeholder). */
export function formatMinSec(seconds: number | null | undefined): string {
  if (seconds == null || seconds <= 0) return "";
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

export const M_PER_MILE = 1609.344;

/** Pace in the user's unit system: min/km (metric) or min/mi (imperial). */
export function formatPaceIn(meters: number, seconds: number, system: UnitSystem): string {
  if (meters <= 0 || seconds <= 0) return "—";
  if (system === "imperial") {
    const total = Math.round(seconds / (meters / M_PER_MILE));
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")} /mi`;
  }
  return formatPace(meters, seconds);
}

// --- exercise-picker recents ------------------------------------------------------------
export interface RecentExercise {
  name: string;
  measurement_type: MeasurementType;
  catalog_item_id: string | null;
}

/**
 * The last `limit` DISTINCT exercises across the given sessions, most recent first — the
 * picker's "Recent" shelf. TWIN: Android `ui/ExerciseScreen.kt` recentExercises.
 */
export function recentExercises(sessions: WorkoutSession[], limit = 8): RecentExercise[] {
  const out: RecentExercise[] = [];
  const seen = new Set<string>();
  for (const s of [...sessions].sort((a, b) => b.performed_on.localeCompare(a.performed_on))) {
    for (const ex of s.exercises) {
      const n = ex.name?.trim();
      if (!n) continue;
      const key = n.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ name: n, measurement_type: ex.measurement_type, catalog_item_id: ex.catalog_item_id });
      if (out.length >= limit) return out;
    }
  }
  return out;
}

// --- weekly sets-per-muscle vs volume landmarks ------------------------------------------
// Weekly hard-set landmarks per muscle: MEV (minimum effective volume) → MRV (maximum
// recoverable volume). Sets between the two are the productive range; below MEV won't grow,
// above MRV is likely junk volume you can't recover from. The per-muscle numbers are
// approximate coaching ranges, not study results. The evidence for the overall range:
// Schoenfeld, Ogborn & Krieger, J Sports Sci 35(11):1073-1082 (10+ weekly sets per
// muscle grow more than fewer) and Baz-Valle et al., J Hum Kinet 81:199-210 (12-20
// weekly sets per muscle group a reasonable standard). Keys match the seeded catalog's muscle
// vocabulary. "cardio" is not a muscle and is excluded. Twin: Android `ui/ExerciseScreen.kt` MUSCLE_LANDMARKS.
export const MUSCLE_LANDMARKS: Record<string, { mev: number; mrv: number }> = {
  chest: { mev: 8, mrv: 22 },
  back: { mev: 10, mrv: 25 },
  lats: { mev: 10, mrv: 22 },
  shoulders: { mev: 8, mrv: 26 },
  quadriceps: { mev: 8, mrv: 20 },
  hamstrings: { mev: 6, mrv: 20 },
  glutes: { mev: 4, mrv: 16 },
  biceps: { mev: 8, mrv: 26 },
  triceps: { mev: 6, mrv: 18 },
  calves: { mev: 8, mrv: 20 },
  forearms: { mev: 2, mrv: 20 },
  traps: { mev: 4, mrv: 26 },
  abs: { mev: 0, mrv: 25 },
  core: { mev: 0, mrv: 25 },
};

/**
 * Hard sets (completed, non-warmup) credited to each muscle across the given sessions —
 * primary muscles score 1.0 per set, secondary muscles 0.5 (fractional credit). The
 * caller passes the window (e.g. the current week). Skips exercises with no catalog match and
 * the non-muscle "cardio" tag. Twin: Android `ui/ExerciseScreen.kt` setsByMuscle.
 */
export function setsByMuscle(
  sessions: WorkoutSession[],
  catalog: ExerciseCatalogItem[],
): { muscle: string; sets: number }[] {
  const byId = new Map(catalog.map((c) => [c.id, c]));
  const byName = new Map(catalog.map((c) => [c.name.toLowerCase(), c]));
  const totals = new Map<string, number>();
  for (const s of sessions) {
    for (const ex of s.exercises) {
      const hard = ex.sets.filter(isCountedSet).length;
      if (hard <= 0) continue;
      const item = (ex.catalog_item_id && byId.get(ex.catalog_item_id)) || byName.get(ex.name.toLowerCase());
      if (!item) continue;
      for (const m of item.primary_muscles ?? []) {
        if (m === "cardio") continue;
        totals.set(m, (totals.get(m) ?? 0) + hard);
      }
      for (const m of item.secondary_muscles ?? []) {
        if (m === "cardio") continue;
        totals.set(m, (totals.get(m) ?? 0) + hard * 0.5);
      }
    }
  }
  return [...totals.entries()]
    .map(([muscle, sets]) => ({ muscle, sets: Math.round(sets * 10) / 10 }))
    .sort((a, b) => b.sets - a.sets);
}

export type MuscleStatus = "low" | "optimal" | "high" | "unknown";

/** A muscle's weekly hard-set count vs its landmarks: below MEV = low, above MRV = high. */
export function muscleSetStatus(muscle: string, sets: number): MuscleStatus {
  const lm = MUSCLE_LANDMARKS[muscle.toLowerCase()];
  if (!lm) return "unknown";
  if (sets < lm.mev) return "low";
  if (sets > lm.mrv) return "high";
  return "optimal";
}

// --- training consistency (calendar heatmap + streaks) ----------------------------------
/** Distinct dates (YYYY-MM-DD) on which any workout was performed. */
export function trainingDays(sessions: WorkoutSession[]): Set<string> {
  return new Set(sessions.map((s) => s.performed_on));
}

/**
 * Current streak (consecutive days trained, counting back from today — or from yesterday if
 * today isn't trained yet, so an active streak isn't "broken" mid-day) and the longest run in
 * the data. Twin: Android `ui/ExerciseScreen.kt` workoutStreak.
 */
export function workoutStreak(
  sessions: WorkoutSession[],
  todayIso: string,
): { current: number; longest: number } {
  const days = trainingDays(sessions);
  if (days.size === 0) return { current: 0, longest: 0 };
  let current = 0;
  let cursor = days.has(todayIso) ? todayIso : addDays(todayIso, -1);
  while (days.has(cursor)) {
    current++;
    cursor = addDays(cursor, -1);
  }
  const sorted = [...days].sort();
  let longest = 0;
  let run = 0;
  let prev: string | null = null;
  for (const d of sorted) {
    run = prev && addDays(prev, 1) === d ? run + 1 : 1;
    if (run > longest) longest = run;
    prev = d;
  }
  return { current, longest };
}

// --- cardio personal records (over Tier-0 route summaries) ------------------------------
export interface CardioPRs {
  longestDistanceM: number;
  fastestPaceSecPerKm: number | null; // best (lowest) sec/km over sessions ≥ 400 m
  mostElevationM: number;
  longestDurationSec: number;
  biggestWeekM: number; // most distance in any Mon–Sun week
}

/**
 * Personal bests across cardio sessions, from the plaintext route summary where present
 * (`total_distance_m`/`moving_seconds`/`elevation_gain_m`) else the decrypted session fields.
 * Twin: Android `ui/ExerciseScreen.kt` cardioPRs.
 */
export function cardioPRs(sessions: WorkoutSession[]): CardioPRs {
  let longestDistanceM = 0;
  let mostElevationM = 0;
  let longestDurationSec = 0;
  let fastestPaceSecPerKm: number | null = null;
  const weekM = new Map<string, number>();
  for (const s of sessions) {
    const dist = s.total_distance_m ?? sessionDistanceM(s);
    const secs = sessionDurationSeconds(s);
    const elev = s.elevation_gain_m ?? 0;
    if (dist > longestDistanceM) longestDistanceM = dist;
    if (elev > mostElevationM) mostElevationM = elev;
    if (secs > longestDurationSec) longestDurationSec = secs;
    if (dist >= 400 && secs > 0) {
      const pace = secs / (dist / 1000);
      if (fastestPaceSecPerKm == null || pace < fastestPaceSecPerKm) fastestPaceSecPerKm = pace;
    }
    if (dist > 0) {
      const wk = startOfWeek(s.performed_on);
      weekM.set(wk, (weekM.get(wk) ?? 0) + dist);
    }
  }
  const biggestWeekM = weekM.size ? Math.max(...weekM.values()) : 0;
  return { longestDistanceM, fastestPaceSecPerKm, mostElevationM, longestDurationSec, biggestWeekM };
}

// --- activity-type breakdown (Sport & other view) ---------------------------------------
/**
 * Minutes + session count per `activity_type`, most time first. Twin: Android
 * `ui/ExerciseScreen.kt` activityBreakdown.
 */
export function activityBreakdown(
  sessions: WorkoutSession[],
): { activity: string; minutes: number; sessions: number }[] {
  const m = new Map<string, { minutes: number; sessions: number }>();
  for (const s of sessions) {
    const e = m.get(s.activity_type) ?? { minutes: 0, sessions: 0 };
    e.minutes += sessionDurationMinutes(s);
    e.sessions += 1;
    m.set(s.activity_type, e);
  }
  return [...m.entries()]
    .map(([activity, v]) => ({ activity, minutes: v.minutes, sessions: v.sessions }))
    .sort((a, b) => b.minutes - a.minutes);
}
