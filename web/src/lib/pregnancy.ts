/**
 * Pregnancy math + week-by-week reference content — all client-side (the server stores only
 * Tier-0 dates + an encrypted note, so gestational age, trimester and the countdown are
 * derived here). Obstetric convention: gestational age is measured from the last menstrual
 * period (LMP); the estimated due date (EDD) is LMP + 280 days (40 weeks). When only the EDD
 * is known we back-compute LMP = EDD − 280.
 *
 * TWIN: Android `ui/PregnancyScreen.kt` ports this (math + the WEEKS table) — change both
 * together so the two clients show identical weeks/sizes/countdowns.
 */
import type { Pregnancy, PregnancyLog } from "@/lib/types";

export const GESTATION_DAYS = 280; // 40 weeks
/** Furthest back an LMP can plausibly sit for an ongoing pregnancy — bounds the date input so
 *  a typo can't produce "week 104 of 40". Mirrors `MAX_GESTATION_DAYS` in app/schemas. */
export const MAX_GESTATION_DAYS = 320;

function toDay(iso: string): Date {
  return new Date(`${iso}T00:00:00`);
}
function daysBetween(aIso: string, bIso: string): number {
  return Math.round((toDay(aIso).getTime() - toDay(bIso).getTime()) / 86_400_000);
}
function addDaysIso(iso: string, n: number): string {
  const d = toDay(iso);
  d.setDate(d.getDate() + n);
  const p = (x: number) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** The estimated due date (ISO) — explicit due_date, else LMP + 280 days, else null. */
export function dueDate(p: Pregnancy): string | null {
  if (p.due_date) return p.due_date;
  if (p.last_period_date) return addDaysIso(p.last_period_date, GESTATION_DAYS);
  return null;
}

/** The effective LMP (ISO) — explicit last_period_date, else EDD − 280, else null. */
export function lmpDate(p: Pregnancy): string | null {
  if (p.last_period_date) return p.last_period_date;
  if (p.due_date) return addDaysIso(p.due_date, -GESTATION_DAYS);
  return null;
}

export interface GestAge {
  totalDays: number;
  weeks: number;
  days: number; // remainder days into the current week (0–6)
  trimester: 1 | 2 | 3;
  daysUntilDue: number | null;
  progress: number; // 0–1 across the 40 weeks
}

/** Gestational age + trimester + countdown on `today` (ISO). Null if no date anchor. */
export function gestationalAge(p: Pregnancy, todayIso: string): GestAge | null {
  const lmp = lmpDate(p);
  if (!lmp) return null;
  // Clamp to the end-of-tracking date if the pregnancy is over.
  const ref = !p.active && p.ended_on ? p.ended_on : todayIso;
  const totalDays = Math.max(0, daysBetween(ref, lmp));
  const weeks = Math.floor(totalDays / 7);
  const days = totalDays % 7;
  const trimester: 1 | 2 | 3 = weeks < 14 ? 1 : weeks < 28 ? 2 : 3;
  const edd = dueDate(p);
  const daysUntilDue = edd ? daysBetween(edd, todayIso) : null;
  return {
    totalDays,
    weeks,
    days,
    trimester,
    daysUntilDue,
    progress: Math.min(1, Math.max(0, totalDays / GESTATION_DAYS)),
  };
}

export interface WeekInfo {
  week: number;
  size: string; // fruit/veg comparison
  lengthCm: number | null;
  weightG: number | null;
  note: string;
}

// Week-by-week development (approximate, crown-to-rump then crown-to-heel later; widely-used
// fruit/veg size comparisons). Reference content only — not medical advice.
const WEEK_TABLE: [number, string, number | null, number | null, string][] = [
  [4, "poppy seed", 0.1, null, "The embryo implants; the neural tube (brain & spine) begins to form."],
  [5, "sesame seed", 0.2, null, "The heart starts to beat and major organs begin developing."],
  [6, "lentil", 0.5, null, "Facial features and limb buds appear; the heartbeat may be visible on ultrasound."],
  [7, "blueberry", 1.0, null, "Hands and feet emerge as paddles; the brain grows rapidly."],
  [8, "kidney bean", 1.6, 1, "Fingers and toes form; the embryo starts to move (too small to feel)."],
  [9, "grape", 2.3, 2, "Essential organs are in place; the tail is gone — now a fetus."],
  [10, "kumquat", 3.1, 4, "Vital organs are working; nails and hair follicles form."],
  [11, "fig", 4.1, 7, "The baby can open and close fists; tooth buds appear."],
  [12, "lime", 5.4, 14, "Reflexes develop; the kidneys begin producing urine. End of the first trimester."],
  [13, "pea pod", 7.4, 23, "Vocal cords form; fingerprints appear on the tiny fingers."],
  [14, "lemon", 8.7, 43, "The baby can squint and frown; the body grows faster than the head now."],
  [15, "apple", 10.1, 70, "Bones harden; the baby senses light through closed eyelids."],
  [16, "avocado", 11.6, 100, "You may soon feel the first flutters (quickening); the heart pumps lots of blood."],
  [17, "turnip", 13.0, 140, "Fat stores begin; the skeleton shifts from cartilage to bone."],
  [18, "bell pepper", 14.2, 190, "The ears are in position; the baby yawns and hiccups."],
  [19, "mango", 15.3, 240, "A waxy coating (vernix) protects the skin; sensory development peaks."],
  [20, "banana", 16.4, 300, "Halfway there. The anatomy scan is usually around now."],
  [21, "carrot", 26.7, 360, "The baby swallows amniotic fluid; rapid weight gain begins (length now crown-to-heel)."],
  [22, "spaghetti squash", 27.8, 430, "Senses sharpen; the baby looks like a miniature newborn."],
  [23, "large mango", 28.9, 500, "Hearing improves — the baby may respond to loud sounds."],
  [24, "ear of corn", 30.0, 600, "Lungs develop air sacs; the baby reaches viability with medical support."],
  [25, "rutabaga", 34.6, 660, "The baby responds to your voice; hair gains colour."],
  [26, "scallion bunch", 35.6, 760, "Eyes begin to open; lungs practice breathing movements."],
  [27, "cauliflower", 36.6, 875, "Brain activity ramps up. End of the second trimester."],
  [28, "eggplant", 37.6, 1005, "The baby can blink and dream (REM sleep); third trimester begins."],
  [29, "butternut squash", 38.6, 1150, "Muscles and lungs mature; bones fully develop (still soft)."],
  [30, "cabbage", 39.9, 1320, "Brain grows quickly; the baby can regulate its own temperature a little."],
  [31, "coconut", 41.1, 1500, "All five senses work; the baby moves often within a tighter space."],
  [32, "jicama", 42.4, 1700, "Toenails and real hair grow; the baby practises breathing."],
  [33, "pineapple", 43.7, 1920, "Bones harden (the skull stays soft for birth); the immune system strengthens."],
  [34, "cantaloupe", 45.0, 2150, "The central nervous system and lungs mature; the baby may settle head-down."],
  [35, "honeydew melon", 46.2, 2380, "Kidneys are fully developed; the liver processes some waste."],
  [36, "romaine head", 47.4, 2620, "The baby drops lower; most are head-down now, gaining ~28 g a day."],
  [37, "swiss chard", 48.6, 2860, "Considered early term; the baby practises grasping and breathing."],
  [38, "leek", 49.8, 3080, "Organs are ready; lanugo (fine hair) and vernix shed."],
  [39, "mini watermelon", 50.7, 3290, "Full term. The baby's brain and lungs continue to mature."],
  [40, "small pumpkin", 51.2, 3460, "Your due date. Most babies arrive within a week either side."],
];

export const WEEKS: WeekInfo[] = WEEK_TABLE.map(([week, size, lengthCm, weightG, note]) => ({
  week,
  size,
  lengthCm,
  weightG,
  note,
}));

export function weekInfo(week: number): WeekInfo | null {
  if (week < WEEKS[0].week) return null;
  // Clamp to the last known week (40+).
  const clamped = Math.min(week, WEEKS[WEEKS.length - 1].week);
  return WEEKS.find((w) => w.week === clamped) ?? null;
}

export const TRIMESTER_LABEL: Record<1 | 2 | 3, string> = {
  1: "First trimester",
  2: "Second trimester",
  3: "Third trimester",
};

// --- kick / contraction analytics over the logs --------------------------------

export interface KickStats {
  sessions: number;
  lastCount: number | null;
  lastDurationMin: number | null;
}

export function kickStats(logs: PregnancyLog[]): KickStats {
  const sessions = logs.filter((l) => l.kind === "kick_session");
  const last = sessions[0]; // logs come newest-first
  const durMin =
    last?.ended_at && last?.started_at
      ? Math.round(
          (new Date(last.ended_at).getTime() - new Date(last.started_at).getTime()) / 60000,
        )
      : null;
  return {
    sessions: sessions.length,
    lastCount: last?.count ?? null,
    lastDurationMin: durMin,
  };
}

export interface ContractionStats {
  count: number;
  avgDurationSec: number | null;
  avgIntervalMin: number | null; // average time between consecutive contraction starts
}

/** Frequency/duration over the recent contractions (within the last ~2h), the numbers the
 *  "5-1-1 rule" (5 min apart, 1 min long, for 1 hour) is judged against. */
export function contractionStats(logs: PregnancyLog[], windowMs = 2 * 3600_000): ContractionStats {
  const all = logs
    .filter((l) => l.kind === "contraction")
    .map((l) => ({
      start: new Date(l.started_at).getTime(),
      end: l.ended_at ? new Date(l.ended_at).getTime() : null,
    }))
    .sort((a, b) => a.start - b.start);
  if (all.length === 0) return { count: 0, avgDurationSec: null, avgIntervalMin: null };
  const latest = all[all.length - 1].start;
  const recent = all.filter((c) => latest - c.start <= windowMs);
  const durations = recent.filter((c) => c.end).map((c) => (c.end as number) - c.start);
  const intervals: number[] = [];
  for (let i = 1; i < recent.length; i++) intervals.push(recent[i].start - recent[i - 1].start);
  const avg = (xs: number[]) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);
  const avgDur = avg(durations);
  const avgInt = avg(intervals);
  return {
    count: recent.length,
    avgDurationSec: avgDur != null ? Math.round(avgDur / 1000) : null,
    avgIntervalMin: avgInt != null ? Math.round((avgInt / 60000) * 10) / 10 : null,
  };
}
