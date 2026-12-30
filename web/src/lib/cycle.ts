/**
 * Menstrual-cycle labels + analytics. All cycle/period lengths, the current phase, and the
 * next-period / fertile-window predictions are derived CLIENT-SIDE from the decrypted daily
 * logs (the server never reads flow). Pure functions, no deps.
 *
 * TWIN: Android `ui/CycleScreen.kt` and iOS `Screens/CycleScreen.swift` port this math
 * byte-for-byte — change all three together, and keep `cycleEngine.test.ts` in step with
 * `TwinLogicTest.kt` / `TwinLogicTests.swift`.
 *
 * Three rules here also have a SERVER-SIDE twin, because the report and the assistant compute
 * their own summaries without a key-holding client: `detectPeriodStarts`'s "spotting alone is
 * not a period" rule is mirrored in `app/services/report_share.py::_cycle_summary` and
 * `app/rag/structured.py::_cycle_lines`. Change those with it or the clinician report and the
 * app will disagree about how many cycles someone has had.
 */
import type { CycleLog } from "@/lib/types";

export type Flow = "spotting" | "light" | "medium" | "heavy";

/** A whole-day save names the revision it replaces (`expected_updated_at`, null when no day was
 * saved); the server refuses a stale one with 409 `cycle_day_conflict` and writes nothing.
 * TWIN (copy byte-identical): Android `ui/CycleScreen.kt` / iOS `Screens/CycleScreen.swift`
 * `CYCLE_DAY_CONFLICT`, and the server's message in `app/api/cycle.py`. */
export const CYCLE_DAY_CONFLICT = "This day changed on another device. Review it before saving.";
export const CYCLE_DAY_DELETE_CONFLICT = "This day changed on another device. Review it before deleting.";
/** 409 `cycle_day_private`: the day was left out of what this device reads, so the form showed it
 * as empty. Nothing was stored and another try can't help; the form keeps what was typed.
 * TWIN (copy byte-identical): the same names on Android and iOS, and the server's message. */
export const CYCLE_DAY_PRIVATE = "This day already has a private entry, and this device doesn't have the key for it.";
function isCycleDayRefusal(err: unknown, code: string): boolean {
  const e = err as { status?: unknown; detail?: unknown; isApiResponse?: unknown } | null;
  const d = e?.detail as { code?: unknown } | null | undefined;
  return e?.status === 409 && e.isApiResponse === true && d?.code === code;
}
export const isCycleDayConflict = (err: unknown): boolean => isCycleDayRefusal(err, "cycle_day_conflict");
export const isCycleDayPrivate = (err: unknown): boolean => isCycleDayRefusal(err, "cycle_day_private");
/** 409 `cycle_day_unreadable`: the saved day can't be opened, and the save didn't say it means to
 * replace it. Its words are the journal's (`JOURNAL_UNREADABLE_COPY.refused`). */
export const isCycleDayUnreadable = (err: unknown): boolean => isCycleDayRefusal(err, "cycle_day_unreadable");

/** Whether the day editor must read `day` itself. The list read holds the newest days only (two
 * years, 2,000 rows), so a day before its oldest row may be saved without being listed. An empty
 * list says that of any day before today. TWIN: Android `ui/CycleScreen.kt` / iOS
 * `Screens/CycleScreen.swift` `cycleDayNeedsRead`. */
export function cycleDayNeedsRead(day: string, listed: readonly { logged_on: string }[], today: string): boolean {
  return listed.every((row) => day < row.logged_on) && day < today;
}

/** TWIN (copy byte-identical): Android `ui/CycleScreen.kt` / iOS `Screens/CycleScreen.swift`. */
export const CYCLE_DAY_UNREAD = "Couldn't load this day, so it can't be saved yet.";
export const LOAD_CYCLE_DAY_AGAIN = "Load this day again";
/** The question before a damaged day is deleted: nobody can say what it holds. */
export const CYCLE_DAMAGED_DELETE = "What it says can't be shown. Deleting it removes it for good.";

export const FLOW_OPTIONS: Flow[] = ["spotting", "light", "medium", "heavy"];

export const FLOW_LABEL: Record<Flow, string> = {
  spotting: "Spotting",
  light: "Light",
  medium: "Medium",
  heavy: "Heavy",
};

/** Intensity rank (for colour scaling); spotting < light < medium < heavy. */
export const FLOW_RANK: Record<Flow, number> = { spotting: 1, light: 2, medium: 3, heavy: 4 };

export const COMMON_SYMPTOMS = [
  "cramps",
  "headache",
  "bloating",
  "tender breasts",
  "fatigue",
  "acne",
  "backache",
  "nausea",
  "cravings",
  "insomnia",
  "diarrhea",
  "constipation",
  // Perimenopause-relevant symptoms (cycles often turn irregular in the 40s).
  "hot flashes",
  "night sweats",
  "mood swings",
  "low libido",
  "dizziness",
];

// --- Fertility-awareness fields (TTC + ovulation confirmation) ----------------
export type LHTest = "positive" | "negative";
export type CervicalMucus = "dry" | "sticky" | "creamy" | "eggwhite" | "watery";
export type SexualActivity = "none" | "protected" | "unprotected";

export const MUCUS_OPTIONS: CervicalMucus[] = ["dry", "sticky", "creamy", "eggwhite", "watery"];
export const MUCUS_LABEL: Record<CervicalMucus, string> = {
  dry: "Dry",
  sticky: "Sticky",
  creamy: "Creamy",
  eggwhite: "Egg-white",
  watery: "Watery",
};
export const ACTIVITY_OPTIONS: SexualActivity[] = ["none", "protected", "unprotected"];
export const ACTIVITY_LABEL: Record<SexualActivity, string> = {
  none: "None",
  protected: "Protected",
  unprotected: "Unprotected",
};

export const COMMON_MOODS = [
  "happy",
  "calm",
  "energetic",
  "irritable",
  "anxious",
  "sad",
  "tired",
];

export type Phase =
  | "menstrual"
  | "follicular"
  | "fertile"
  | "luteal"
  | "late"
  | "pregnancy"
  | "postpartum"
  | "unknown";

export const PHASE_LABEL: Record<Phase, string> = {
  menstrual: "Period",
  follicular: "Follicular",
  fertile: "Fertile window",
  luteal: "Luteal",
  late: "Late",
  pregnancy: "Pregnant",
  postpartum: "Postpartum",
  unknown: "—",
};

/** Options that steer prediction: an active pregnancy suspends period/fertile predictions, and
 *  user-declared expected lengths seed predictions before enough cycles are logged to measure
 *  the real averages. */
export interface CycleOptions {
  /** True when the person has an active pregnancy — suspends next-period / fertile predictions. */
  pregnant?: boolean;
  /** User-declared typical cycle length (days); used only until measured averages exist. */
  expectedCycleLength?: number | null;
  /** User-declared typical period length (days); used only until measured averages exist. */
  expectedPeriodLength?: number | null;
  /** True after a pregnancy ends and before the first period back — suspends predictions
   *  rather than rolling a stale pre-pregnancy period start forward. */
  postpartum?: boolean;
  /** ISO date the pregnancy ended. A period logged after it means cycles have resumed, so the
   *  postpartum suspension lifts on its own. */
  postpartumSince?: string | null;
  /** True when the person uses contraception that suppresses ovulation (continuous pill, IUD,
   *  implant). Periods are still predicted; the fertile window is not drawn. User-declared —
   *  never inferred from a medication name. */
  suppressesOvulation?: boolean;
}

/** The options from the person's pregnancies and cycle preference: the ONE place this happens, so
 *  no surface can forget the pause after a birth or the contraception that hides the fertile
 *  window. Callers with live reads withhold the phase and every prediction until both are known.
 *  TWIN: Android `ui/CycleScreen.kt` / iOS `Screens/CycleScreen.swift` `cycleOptionsFor`. */
export function cycleOptionsFor(
  pregnancies: { active?: boolean | null; ended_on?: string | null }[],
  pref:
    | {
        suppresses_ovulation?: boolean;
        expected_cycle_length?: number | null;
        expected_period_length?: number | null;
      }
    | null
    | undefined,
): CycleOptions {
  const pregnant = pregnancies.some((p) => p.active);
  // The most recent pregnancy that has ENDED. Until a period is logged after it, cycles have not
  // restarted: predicting from the pre-pregnancy period start would be most of a year stale.
  // `analyzeCycles` lifts the suspension itself once a later period appears.
  const endedOn =
    pregnancies
      .flatMap((p) => (!p.active && p.ended_on ? [p.ended_on] : []))
      .sort()
      .pop() ?? null;
  return {
    pregnant,
    postpartum: !pregnant && endedOn !== null,
    postpartumSince: endedOn,
    suppressesOvulation: pref?.suppresses_ovulation ?? false,
    expectedCycleLength: pref?.expected_cycle_length ?? null,
    expectedPeriodLength: pref?.expected_period_length ?? null,
  };
}

export interface CycleStats {
  loggedDays: number;
  completedCycles: number;
  avgCycleLength: number | null;
  avgPeriodLength: number | null;
  /** The length every phase and prediction uses: measured, else declared, else 28 days. */
  cycleLength: number;
  cycleLengthRange: [number, number] | null;
  regularity: "regular" | "irregular" | "unknown";
  /** ISO date of the most recent period start. */
  lastPeriodStart: string | null;
  /** ISO dates of every detected period start, oldest→newest. */
  periodStarts: string[];
  currentCycleDay: number | null;
  phase: Phase;
  /** Predicted next-period start (ISO); uses the average cycle length, else a 28-day default. */
  nextPeriod: string | null;
  /** Confidence window for the next period (ISO earliest..latest), widened by how much the
   *  user's cycle length varies — so an irregular cycle shows a range, not a false-precise day. */
  nextPeriodRange: [string, string] | null;
  daysUntilNextPeriod: number | null;
  /** Days past the predicted date when the period is overdue beyond the confidence window,
   *  else null. Non-null ⇒ `phase === "late"`. */
  daysLate: number | null;
  ovulation: string | null;
  /** The day ovulation was OBSERVED to have happened (a sustained BBT rise or a positive LH
   *  test), or null when neither signal is present. `ovulation` prefers this over the
   *  forecast-derived estimate. */
  ovulationConfirmed: string | null;
  /** Which signal confirmed it, for labelling ("confirmed" vs "predicted"). */
  ovulationSource: "bbt" | "lh" | null;
  fertileWindow: [string, string] | null;
  /** The person's contraception stops ovulation: no day of theirs, past ones included, is fertile. */
  suppressesOvulation: boolean;
  /** True when the prediction used the 28-day fallback (too little history). */
  predictionIsEstimate: boolean;
  /** Spread of observed cycle lengths in days (max−min); drives the confidence range. */
  cycleVariability: number | null;
  /** A plain-language note when cycles are irregular (predictions approximate; possible
   *  perimenopause/other causes — discuss with a clinician). Null when regular/unknown. */
  insight: string | null;
}

// --- date helpers (treat the YYYY-MM-DD as a calendar day, TZ-safe) -----------
function toDay(iso: string): Date {
  return new Date(`${iso}T00:00:00`);
}
function isoOf(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
export function addDaysIso(iso: string, n: number): string {
  const d = toDay(iso);
  d.setDate(d.getDate() + n);
  return isoOf(d);
}
export function daysBetween(aIso: string, bIso: string): number {
  return Math.round((toDay(aIso).getTime() - toDay(bIso).getTime()) / 86_400_000);
}
export function todayIso(): string {
  return isoOf(new Date());
}

const DEFAULT_CYCLE = 28;
const LUTEAL = 14; // ovulation ≈ next period − 14 days
const FERTILE_BEFORE = 5; // fertile window opens ~5 days before ovulation (sperm survival)
const FERTILE_AFTER = 1; // …and closes ~1 day after it (the egg stays viable ~24h)
// Ovulation confirmation from a biphasic BBT chart: N high readings above the mean of the
// preceding M, by at least this many °C. Values are stored canonically in °C.
const BBT_BASELINE_DAYS = 6;
const BBT_HIGH_DAYS = 3;
const BBT_SHIFT_C = 0.2;
const LH_SURGE_TO_OVULATION = 1; // a positive LH test precedes ovulation by ~a day
// How far past the predicted date a period is simply "late" rather than a missed log. Scaled by
// the user's own variability, then floored so a very regular cycle still gets a day's grace.
const LATE_GRACE_DAYS = 1;

function mean(xs: number[]): number {
  return xs.reduce((a, b) => a + b, 0) / xs.length;
}

/** The days with a flow, and one or two damaged days between two of them: what such a day said is
 *  unknown, and read as "no bleeding" it would split one period in two. A longer gap may be the time
 *  between two periods.
 *  TWIN: Android `ui/CycleScreen.kt` / iOS `Screens/CycleScreen.swift` `bleedingDays`, server
 *  `app/services/cycle.py` `bleeding_days`. */
export function bleedingDays(logs: Pick<CycleLog, "logged_on" | "flow" | "unreadable">[]): Set<string> {
  const bleeding = new Set(logs.filter((l) => l.flow).map((l) => l.logged_on));
  const unreadable = new Set(logs.filter((l) => l.unreadable).map((l) => l.logged_on));
  for (const day of [...unreadable].sort()) {
    const next = addDaysIso(day, 1);
    const gap = unreadable.has(next) ? [day, next] : [day];
    if (bleeding.has(addDaysIso(day, -1)) && bleeding.has(addDaysIso(gap[gap.length - 1], 1))) gap.forEach((d) => bleeding.add(d));
  }
  return bleeding;
}

/** Period starts = a bleeding day whose previous calendar day had no bleeding — but spotting
 *  alone doesn't open a period. Ovulation spotting, implantation spotting and breakthrough
 *  bleeding on contraception each forge a false cycle start, which shortens the measured
 *  average, widens the range, and can flip the regularity verdict to "irregular". A start must
 *  reach `light` (FLOW_RANK ≥ 2), or its next day that opens must.
 *  TWIN: app/services/cycle.py `period_starts`, Android and iOS `detectPeriodStarts`. */
export function detectPeriodStarts(logs: CycleLog[]): string[] {
  const bleeding = bleedingDays(logs);
  const strong = new Set(
    logs.filter((l) => l.flow && FLOW_RANK[l.flow] >= FLOW_RANK.light).map((l) => l.logged_on),
  );
  const unreadable = new Set(logs.filter((l) => l.unreadable).map((l) => l.logged_on));
  const nextOpen = (day: string) => {
    let next = addDaysIso(day, 1);
    while (unreadable.has(next) && bleeding.has(next)) next = addDaysIso(next, 1);
    return next;
  };
  const days = [...bleeding].sort();
  return days.filter((d) => !bleeding.has(addDaysIso(d, -1)) && (strong.has(d) || strong.has(nextOpen(d))));
}

/** The day a sustained BBT rise confirms ovulation already happened, or null.
 *
 *  The classic fertility-awareness rule: three consecutive readings above the mean of the six
 *  before them by at least `BBT_SHIFT_C`. Ovulation is the day BEFORE the first high reading.
 *  This is a confirmation, never a prediction — the shift only shows up after the fact. */
export function confirmOvulationFromBbt(logs: CycleLog[], since: string | null): string | null {
  const temps = logs
    .filter((l) => l.bbt != null && (!since || l.logged_on >= since))
    .sort((a, b) => (a.logged_on < b.logged_on ? -1 : 1));
  for (let i = BBT_BASELINE_DAYS; i + BBT_HIGH_DAYS <= temps.length; i++) {
    const baseline = temps.slice(i - BBT_BASELINE_DAYS, i).map((t) => t.bbt as number);
    const highs = temps.slice(i, i + BBT_HIGH_DAYS).map((t) => t.bbt as number);
    const threshold = mean(baseline) + BBT_SHIFT_C;
    if (highs.every((t) => t >= threshold)) return addDaysIso(temps[i].logged_on, -1);
  }
  return null;
}

/** The day a positive LH (ovulation) test implies ovulation, or null. A surge precedes
 *  ovulation by roughly a day. */
export function confirmOvulationFromLh(logs: CycleLog[], since: string | null): string | null {
  const positives = logs
    .filter((l) => l.lh_test === "positive" && (!since || l.logged_on >= since))
    .map((l) => l.logged_on)
    .sort();
  const last = positives[positives.length - 1];
  return last ? addDaysIso(last, LH_SURGE_TO_OVULATION) : null;
}

function periodLengthFrom(start: string, bleeding: Set<string>): number {
  let n = 0;
  let cur = start;
  while (bleeding.has(cur)) {
    n += 1;
    cur = addDaysIso(cur, 1);
  }
  return n;
}

export function analyzeCycles(
  logs: CycleLog[],
  today = todayIso(),
  opts: CycleOptions = {},
): CycleStats {
  const bleeding = bleedingDays(logs);
  const starts = detectPeriodStarts(logs);

  const cycleLengths: number[] = [];
  for (let i = 1; i < starts.length; i++) cycleLengths.push(daysBetween(starts[i], starts[i - 1]));
  // Period lengths for completed periods (exclude an in-progress current period).
  const periodLengths = starts
    .map((s) => periodLengthFrom(s, bleeding))
    .filter((n) => n > 0);

  const avgCycleLength = cycleLengths.length ? Math.round(mean(cycleLengths)) : null;
  const avgPeriodLength = periodLengths.length ? Math.round(mean(periodLengths)) : null;
  const cycleLengthRange: [number, number] | null = cycleLengths.length
    ? [Math.min(...cycleLengths), Math.max(...cycleLengths)]
    : null;
  const regularity: CycleStats["regularity"] =
    cycleLengths.length < 2
      ? "unknown"
      : cycleLengthRange && cycleLengthRange[1] - cycleLengthRange[0] <= 7
        ? "regular"
        : "irregular";

  const lastPeriodStart = starts.length ? starts[starts.length - 1] : null;
  // Prefer the *measured* average; fall back to the user's declared expected length (so
  // predictions work from cycle 1), then the population default only if neither exists.
  const cycleLen = avgCycleLength ?? opts.expectedCycleLength ?? DEFAULT_CYCLE;
  // Still an "estimate" whenever there's no measured average to lean on (whether the fallback
  // is the user's expected length or the population default).
  const predictionIsEstimate = avgCycleLength === null;

  // Confidence margin: half the observed spread of cycle lengths, clamped to 1–7 days, so an
  // irregular cycle yields a wider window rather than a false-precise single day.
  const cycleVariability = cycleLengthRange ? cycleLengthRange[1] - cycleLengthRange[0] : null;
  const margin =
    cycleVariability !== null ? Math.min(7, Math.max(1, Math.round(cycleVariability / 2))) : 2;

  let currentCycleDay: number | null = null;
  let nextPeriod: string | null = null;
  let nextPeriodRange: [string, string] | null = null;
  let ovulation: string | null = null;
  let fertileWindow: [string, string] | null = null;
  let phase: Phase = "unknown";
  let daysUntilNextPeriod: number | null = null;
  let daysLate: number | null = null;
  let ovulationConfirmed: string | null = null;
  let ovulationSource: CycleStats["ovulationSource"] = null;

  // Postpartum: cycles have not restarted yet, so the pre-pregnancy period start is stale by
  // most of a year. Rolling it forward would show a confident cycle day, phase and fertile
  // window derived from nothing — the same trap pregnancy already avoids.
  const postpartum =
    !!opts.postpartum &&
    (!lastPeriodStart || !opts.postpartumSince || lastPeriodStart < opts.postpartumSince);

  if (opts.pregnant) {
    // An active pregnancy suspends the whole cycle: no next period, ovulation or fertile
    // window to predict (they'd be wrong and distressing). Historical stats above still stand.
    phase = "pregnancy";
  } else if (postpartum) {
    phase = "postpartum";
  } else if (lastPeriodStart) {
    currentCycleDay = daysBetween(today, lastPeriodStart) + 1;
    nextPeriod = addDaysIso(lastPeriodStart, cycleLen);
    // Past the prediction? Say so. Rolling silently forward hid one of the highest-salience
    // events in cycle tracking — for conception, contraception failure and perimenopause alike.
    const overdueBy = -daysBetween(nextPeriod, today);
    const grace = Math.max(LATE_GRACE_DAYS, margin);
    if (overdueBy > grace) daysLate = overdueBy;
    nextPeriodRange = [addDaysIso(nextPeriod, -margin), addDaysIso(nextPeriod, margin)];
    daysUntilNextPeriod = daysBetween(nextPeriod, today);

    // Ovulation: prefer what was OBSERVED this cycle over the forecast-derived estimate.
    // A temperature shift is the stronger signal — it's a confirmation that ovulation HAPPENED,
    // where an LH surge only says the body is trying to.
    const fromBbt = confirmOvulationFromBbt(logs, lastPeriodStart);
    const fromLh = fromBbt ? null : confirmOvulationFromLh(logs, lastPeriodStart);
    ovulationConfirmed = fromBbt ?? fromLh;
    ovulationSource = fromBbt ? "bbt" : fromLh ? "lh" : null;
    if (opts.suppressesOvulation) {
      // Hormonal contraception that suppresses ovulation: there is no fertile window to draw,
      // and drawing one anyway is the most consequential thing this page could get wrong.
      ovulation = null;
      fertileWindow = null;
      ovulationConfirmed = null;
      ovulationSource = null;
    } else {
      ovulation = ovulationConfirmed ?? addDaysIso(nextPeriod, -LUTEAL);
      fertileWindow = [
        addDaysIso(ovulation, -FERTILE_BEFORE),
        addDaysIso(ovulation, FERTILE_AFTER),
      ];
    }

    const periodLen = avgPeriodLength ?? opts.expectedPeriodLength ?? 5;
    if (bleeding.has(today) || currentCycleDay <= periodLen) phase = "menstrual";
    else if (daysLate !== null) phase = "late";
    else if (
      fertileWindow &&
      daysBetween(today, fertileWindow[0]) >= 0 &&
      daysBetween(fertileWindow[1], today) >= 0
    )
      phase = "fertile";
    else if (ovulation && daysBetween(today, ovulation) > 0) phase = "luteal";
    else if (!ovulation && currentCycleDay > cycleLen / 2) phase = "luteal";
    else phase = "follicular";
  }

  let insight: string | null = null;
  if (regularity === "irregular" && cycleVariability !== null) {
    insight =
      `Your cycle length varies by about ${cycleVariability} days, so predictions are ` +
      "approximate. Irregular cycles are common and often normal, but persistent irregularity " +
      "(especially over 40) can signal perimenopause, PCOS, thyroid or other causes — worth " +
      "discussing with a clinician.";
  }

  return {
    loggedDays: logs.length,
    completedCycles: cycleLengths.length,
    avgCycleLength,
    avgPeriodLength,
    cycleLength: cycleLen,
    cycleLengthRange,
    regularity,
    lastPeriodStart,
    periodStarts: starts,
    currentCycleDay,
    phase,
    nextPeriod,
    nextPeriodRange,
    daysUntilNextPeriod,
    daysLate,
    ovulationConfirmed,
    ovulationSource,
    ovulation,
    fertileWindow,
    suppressesOvulation: opts.suppressesOvulation ?? false,
    predictionIsEstimate,
    cycleVariability,
    insight,
  };
}

// --- BBT + symptom-pattern analytics -----------------------------------------

/** Basal-body-temperature points (date + value), oldest→newest, for the chart — shows the
 *  post-ovulation biphasic shift. */
export function bbtSeries(logs: CycleLog[]): { date: string; value: number }[] {
  return logs
    .filter((l) => typeof l.bbt === "number")
    .map((l) => ({ date: l.logged_on, value: l.bbt as number }))
    .sort((a, b) => (a.date < b.date ? -1 : 1));
}

export interface SymptomPattern {
  symptom: string;
  /** Count of logged occurrences per phase (only days we could phase-classify). */
  byPhase: Record<Phase, number>;
  total: number;
  /** The phase where this symptom most concentrates (for the "X clusters in your Y phase" line). */
  topPhase: Phase | null;
}

/** Which cycle phase a given date falls in, relative to the period starts (for back-dating a
 *  symptom to the phase it occurred in). Returns "unknown" outside any known cycle. With
 *  contraception that stops ovulation there is no fertile phase, and the cycle splits in half as
 *  today's phase in `analyzeCycles` does.
 *  TWIN: Android `ui/CycleScreen.kt` / iOS `Screens/CycleScreen.swift` `phaseOfDay`. */
export function phaseOfDay(iso: string, s: CycleStats): Phase {
  const starts = s.periodStarts;
  if (starts.length === 0) return "unknown";
  // Find the period start on/before this date.
  let start: string | null = null;
  for (const ps of starts) if (daysBetween(iso, ps) >= 0) start = ps;
  if (start === null) return "unknown";
  const cycleLen = s.cycleLength;
  const day = daysBetween(iso, start) + 1; // 1-based cycle day
  const periodLen = s.avgPeriodLength ?? 5;
  const ovDay = cycleLen - LUTEAL; // ovulation cycle-day
  if (day <= periodLen) return "menstrual";
  if (s.suppressesOvulation) return day > cycleLen / 2 ? "luteal" : "follicular";
  if (day >= ovDay - FERTILE_BEFORE && day <= ovDay) return "fertile";
  if (day > ovDay) return "luteal";
  return "follicular";
}

/** The phases symptom patterns are sorted into, in cycle order. TWIN: Android / iOS `patternPhases`. */
export function patternPhases(s: CycleStats): Phase[] {
  return s.suppressesOvulation
    ? ["menstrual", "follicular", "luteal"]
    : ["menstrual", "follicular", "fertile", "luteal"];
}

/** For each logged symptom, how its occurrences distribute across cycle phases — surfaces
 *  patterns like "headaches cluster in your luteal phase". */
export function symptomPhasePatterns(logs: CycleLog[], s: CycleStats): SymptomPattern[] {
  const empty = (): Record<Phase, number> => ({
    menstrual: 0,
    follicular: 0,
    fertile: 0,
    luteal: 0,
    late: 0,
    pregnancy: 0,
    postpartum: 0,
    unknown: 0,
  });
  const map = new Map<string, Record<Phase, number>>();
  for (const l of logs) {
    if (!l.symptoms?.length) continue;
    const phase = phaseOfDay(l.logged_on, s);
    if (phase === "unknown") continue;
    for (const sym of l.symptoms) {
      if (!map.has(sym)) map.set(sym, empty());
      map.get(sym)![phase] += 1;
    }
  }
  const out: SymptomPattern[] = [];
  for (const [symptom, byPhase] of map) {
    const total = Object.values(byPhase).reduce((a, b) => a + b, 0);
    if (total < 2) continue; // need a couple of occurrences to call a pattern
    let topPhase: Phase | null = null;
    let best = 0;
    for (const p of patternPhases(s)) {
      if (byPhase[p] > best) {
        best = byPhase[p];
        topPhase = p;
      }
    }
    out.push({ symptom, byPhase, total, topPhase });
  }
  return out.sort((a, b) => b.total - a.total);
}

/** Day classification for a calendar cell, given the logs + computed stats. */
export type DayMark = "period" | "predicted-period" | "fertile" | "ovulation" | "logged" | null;

export function classifyDay(iso: string, logByDay: Map<string, CycleLog>, s: CycleStats): DayMark {
  const log = logByDay.get(iso);
  if (log?.flow) return "period";
  if (s.ovulation === iso) return "ovulation";
  if (s.fertileWindow && daysBetween(iso, s.fertileWindow[0]) >= 0 && daysBetween(s.fertileWindow[1], iso) >= 0)
    return "fertile";
  // Predicted-period band: nextPeriod for avg period length.
  if (s.nextPeriod) {
    const len = s.avgPeriodLength ?? 5;
    if (daysBetween(iso, s.nextPeriod) >= 0 && daysBetween(iso, s.nextPeriod) < len) return "predicted-period";
  }
  // Fertility-only days (BBT / LH / mucus / activity) count as logged too — a daily BBT
  // tracker's calendar must not read as "not logged".
  if (
    log &&
    (log.unreadable ||
      (log.symptoms?.length ?? 0) > 0 ||
      log.mood ||
      log.notes ||
      log.bbt != null ||
      log.lh_test ||
      log.cervical_mucus ||
      log.sexual_activity)
  )
    return "logged";
  return null;
}
