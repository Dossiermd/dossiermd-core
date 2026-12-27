/**
 * Vaccine catalog + recommended schedule + due/overdue logic — client-side reference data
 * (a curated subset of the routine CDC/childhood + adolescent + adult schedule). The backend
 * stores administered doses (Tier-0 code/dose/date); "due / overdue / up-to-date" is derived
 * here from the member's date of birth + those doses, so the server never needs the schedule.
 *
 * TWIN: Android `ui/ImmunizationsScreen.kt` ports this (catalog + schedule + status math) —
 * keep both in sync, with iOS `Screens/ImmunizationsScreen.swift`. Ages and statuses are pinned
 * on all three by `tests/fixtures/immunization_schedule_v1.json`. This is a *curated* schedule for tracking convenience, NOT medical advice;
 * always follow your clinician + national schedule.
 */
import type { Immunization } from "@/lib/types";
import { formatDate } from "@/lib/utils";

export type VaccineCategory = "childhood" | "adolescent" | "adult";

export interface VaccineDose {
  dose: number;
  /** Recommended age in months for this dose (0 = birth). */
  months: number;
  /** Human age label, e.g. "2 months", "4–6 years". One starting "+" ("+6 months later") counts
   *  from the dose before, so age alone never dates it. */
  label: string;
  /**
   * Shortest wait after the dose before; `late` replaces it from an age of either dose. CLINICAL
   * REFERENCE DATA from the CDC catch-up table (ages 18 or younger, July 2025). Where one wait
   * covers several cases of the table, the longest stands, so a dated dose never brings the next
   * one too early. Pinned by the shared fixture's `intervals`.
   */
  after?: DoseWait;
  /** Age in months before which the wait never ends: a hepatitis A dose given for travel before the
   *  first birthday does not count, so dose 2 is never due before 18 months. */
  minMonths?: number;
  late?: {
    after: DoseWait;
    /** For a dose that would fall at this age or later. */
    fromMonths?: number;
    /** For a dose before given at this age or later, and then not before `fromMonths` either. */
    previousFromMonths?: number;
  };
}

export interface DoseWait {
  weeks?: number;
  months?: number;
}

export interface Vaccine {
  code: string;
  name: string;
  category: VaccineCategory;
  /** True for vaccines given on a repeating basis (e.g. flu) rather than a fixed series. */
  recurring?: boolean;
  /**
   * Age in months from which the ROUTINE schedule no longer applies (`Y(7)` = closed on the 7th
   * birthday); undefined = open-ended.
   * Without it, `ageMonths >= dose.months + grace` stays true forever and a 47-year-old is
   * told he is overdue for rotavirus. Catch-up dose counts are deliberately out of
   * scope — this catalog is a tracking convenience, not medical advice.
   *
   * CLINICAL REFERENCE DATA. These values are a routine-schedule default pending clinical
   * review (tracked as an issue); the tests assert behaviour, never the numbers, so any one
   * of them can be corrected without breaking the suite. Keep them identical across the
   * Android/iOS twins.
   */
  maxMonths?: number;
  /** The day `maxMonths` is reached is still open. */
  openOnMaxDay?: boolean;
  /** Last day of life, in days, on which the series may start. Past it, a series with no dose on
   *  record is closed: it is not a missed dose. */
  lastStartDays?: number;
  doses: VaccineDose[];
}

// Months helpers
const Y = (n: number) => n * 12;

export const VACCINES: Vaccine[] = [
  {
    code: "hepb",
    name: "Hepatitis B",
    category: "childhood",
    maxMonths: Y(19), // routine childhood series, catch-up through 18
    doses: [
      { dose: 1, months: 0, label: "Birth" },
      { dose: 2, months: 1, label: "1–2 months", after: { weeks: 4 } },
      { dose: 3, months: 6, label: "6–18 months", after: { weeks: 12 } }, // 8 weeks, and 16 after dose 1
    ],
  },
  {
    code: "rv",
    name: "Rotavirus",
    category: "childhood",
    maxMonths: 8, // the last dose is given by 8 months, 0 days
    openOnMaxDay: true,
    lastStartDays: 104, // 14 weeks, 6 days
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months", after: { weeks: 4 } },
      { dose: 3, months: 6, label: "6 months", after: { weeks: 4 } },
    ],
  },
  {
    code: "dtap",
    name: "DTaP (diphtheria, tetanus, pertussis)",
    category: "childhood",
    maxMonths: Y(7), // DTaP is for under-7s; Tdap covers older
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months", after: { weeks: 4 } },
      { dose: 3, months: 6, label: "6 months", after: { weeks: 4 } },
      { dose: 4, months: 15, label: "15–18 months", after: { months: 6 } },
      { dose: 5, months: Y(4), label: "4–6 years", after: { months: 6 } },
    ],
  },
  {
    code: "hib",
    name: "Hib (Haemophilus influenzae b)",
    category: "childhood",
    maxMonths: 60, // routine series ends at 59 months
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months", after: { weeks: 4 }, late: { after: { weeks: 8 }, previousFromMonths: 12 } },
      { dose: 3, months: 12, label: "12–15 months", after: { weeks: 8 } },
    ],
  },
  {
    code: "pcv",
    name: "Pneumococcal (PCV)",
    category: "childhood",
    maxMonths: 60, // routine PCV series ends at 59 months
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months", after: { weeks: 4 }, late: { after: { weeks: 8 }, previousFromMonths: 12 } },
      { dose: 3, months: 6, label: "6 months", after: { weeks: 4 }, late: { after: { weeks: 8 }, fromMonths: 12, previousFromMonths: 7 } },
      { dose: 4, months: 12, label: "12–15 months", after: { weeks: 8 } },
    ],
  },
  {
    code: "ipv",
    name: "Polio (IPV)",
    category: "childhood",
    maxMonths: Y(19), // routine childhood series, catch-up through 18
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months", after: { weeks: 4 } },
      { dose: 3, months: 6, label: "6–18 months", after: { weeks: 4 }, late: { after: { months: 6 }, fromMonths: Y(4) } },
      { dose: 4, months: Y(4), label: "4–6 years", after: { months: 6 } },
    ],
  },
  {
    code: "mmr",
    name: "MMR (measles, mumps, rubella)",
    category: "childhood",
    doses: [
      { dose: 1, months: 12, label: "12–15 months" },
      { dose: 2, months: Y(4), label: "4–6 years", after: { weeks: 4 } },
    ],
  },
  {
    code: "varicella",
    name: "Varicella (chickenpox)",
    category: "childhood",
    doses: [
      { dose: 1, months: 12, label: "12–15 months" },
      { dose: 2, months: Y(4), label: "4–6 years", after: { months: 3 }, late: { after: { weeks: 4 }, previousFromMonths: Y(13) } },
    ],
  },
  {
    code: "hepa",
    name: "Hepatitis A",
    category: "childhood",
    maxMonths: Y(19), // routine childhood series, catch-up through 18
    doses: [
      { dose: 1, months: 12, label: "12–23 months" },
      { dose: 2, months: 18, label: "+6 months later", after: { months: 6 }, minMonths: 18 },
    ],
  },
  {
    code: "influenza",
    name: "Influenza (flu)",
    category: "childhood",
    recurring: true,
    doses: [{ dose: 1, months: 6, label: "Yearly from 6 months" }],
  },
  {
    code: "tdap",
    name: "Tdap booster",
    category: "adolescent",
    doses: [{ dose: 1, months: Y(11), label: "11–12 years" }],
  },
  {
    code: "hpv",
    name: "HPV",
    category: "adolescent",
    maxMonths: Y(27), // routine catch-up through 26
    doses: [
      { dose: 1, months: Y(11), label: "11–12 years" },
      { dose: 2, months: Y(11) + 6, label: "+6–12 months, or 1–2 and a third dose from age 15", after: { months: 6 }, late: { after: { weeks: 4 }, previousFromMonths: Y(15) } },
    ],
  },
  {
    code: "menacwy",
    name: "Meningococcal (MenACWY)",
    category: "adolescent",
    maxMonths: Y(24), // routine series ends at 23
    doses: [
      { dose: 1, months: Y(11), label: "11–12 years" },
      { dose: 2, months: Y(16), label: "16 years", after: { weeks: 8 } },
    ],
  },
  {
    code: "covid",
    name: "COVID-19",
    category: "adult",
    recurring: true,
    doses: [{ dose: 1, months: 6, label: "Per current guidance" }],
  },
  {
    code: "td",
    name: "Td booster (tetanus/diphtheria)",
    category: "adult",
    recurring: true,
    doses: [{ dose: 1, months: Y(19), label: "Every 10 years" }],
  },
];

export const VACCINE_BY_CODE: Record<string, Vaccine> = Object.fromEntries(
  VACCINES.map((v) => [v.code, v]),
);

export function vaccineName(code: string): string {
  return VACCINE_BY_CODE[code]?.name ?? code;
}

/** Age in whole months on `todayIso`; null without either day, or for a birth after it. */
export function ageInMonths(birthDate: string | null | undefined, todayIso: string): number | null {
  if (!birthDate || !todayIso || birthDate > todayIso) return null;
  const b = new Date(`${birthDate}T00:00:00`);
  const t = new Date(`${todayIso}T00:00:00`);
  let months = (t.getFullYear() - b.getFullYear()) * 12 + (t.getMonth() - b.getMonth());
  if (t.getDate() < b.getDate()) months -= 1;
  return months;
}

/** `iso` plus calendar months, held to the end of a shorter month, then days (civil dates, no
 *  timezone; the year keeps its four digits, so the result always compares and parses). */
function addToIso(iso: string, months: number, days = 0): string {
  const from = new Date(`${iso}T00:00:00Z`);
  // The last day of the target month, pulled back to the starting day when the month has one.
  const to = new Date(Date.UTC(from.getUTCFullYear(), from.getUTCMonth() + months + 1, 0));
  to.setUTCDate(Math.min(from.getUTCDate(), to.getUTCDate()) + days);
  return to.toISOString().slice(0, 10);
}

const later = (a: string, b: string) => (a > b ? a : b);

export type DoseStatus =
  | "given"
  /** A repeating vaccine (flu, COVID, Td) whose only record has no date: given at some point, but
   *  nothing says it is up to date. */
  | "date_unknown"
  /** An adult with no record of this dose. Many had it before anyone kept a record here, so its
   *  absence is not a missed dose. */
  | "no_record"
  | "due"
  | "overdue"
  | "upcoming"
  /** No date of birth, so nothing about timing can be derived. */
  | "unknown"
  /**
   * The routine window for this vaccine has closed for this person, or its series can no longer be
   * started (rotavirus). Spelled the same as the
   * sibling `ScreeningState` so the two schedule-style features share one vocabulary and the
   * viewer's `filter(row => row.state !== "not_applicable")` idiom transfers unchanged.
   */
  | "not_applicable";

export interface ScheduleDose {
  vaccine: Vaccine;
  dose: VaccineDose;
  status: DoseStatus;
  givenOn: string | null;
  /** The first day the wait after the dose before allows, counted from the latest earlier dose with
   *  a date. A missing dose between could be given today at the earliest, then adds its own wait.
   *  Null with no dated dose to count from. */
  spacedOn: string | null;
  /** An earlier dose is dated in the future, so nothing says yet when this one falls due. */
  afterBooked: boolean;
}

const OVERDUE_GRACE_MONTHS = 1;

/** A dose counted from the dose before ("+6 months later"), not from an age. TWIN: Android/iOS. */
const countsFromDoseBefore = (dose: VaccineDose) => dose.label.startsWith("+");

/** From this age a dose that isn't on record reads "No record", never due or overdue. */
export const ADULT_AGE_MONTHS = Y(18);

/** The first day `dose` may follow a dose given on `previousOn`. TWIN: Android/iOS. */
function spacedFrom(dose: VaccineDose, previousOn: string, birthDate: string | null | undefined, todayIso: string): string {
  const plus = (w: DoseWait = {}) => addToIso(previousOn, w.months ?? 0, 7 * (w.weeks ?? 0));
  const earliest = dose.minMonths != null && birthDate ? addToIso(birthDate, dose.minMonths) : "";
  const on = later(plus(dose.after), earliest);
  if (!dose.late || !birthDate) return on;
  const { fromMonths, after, previousFromMonths } = dose.late;
  const lateFrom = fromMonths == null ? null : addToIso(birthDate, fromMonths);
  if (previousFromMonths != null && previousOn >= addToIso(birthDate, previousFromMonths))
    return later(plus(after), lateFrom ?? "");
  // The age that counts is the one on the day the dose could be given.
  return lateFrom && later(on, todayIso) >= lateFrom ? plus(after) : on;
}

/**
 * Resolve every catalog dose to a status for one person on `todayIso`, from their birth date and
 * the doses already recorded. A dose is `given` if a matching record exists (`date_unknown` for a
 * repeating vaccine recorded without a date), else `due`/`overdue`/`upcoming` by age, with
 * `no_record` in place of the first two for an adult, `not_applicable` once the vaccine's routine
 * window has closed, and `unknown` when there is no date of birth to reason from.
 *
 * A dose also waits out its interval after the dose before (`spacedOn`), and is overdue only a
 * month after BOTH its age and that wait allow it. A "+" dose goes by the interval alone; with no
 * date to count from it is never overdue, and it stays upcoming until the dose before is on record.
 *
 * Every catalog dose gets a row, always — an aged-out one carries `not_applicable` and the
 * SCREENS drop it, so the maths stays total and only the rendering is filtered.
 */
export function scheduleStatus(
  records: Immunization[],
  birthDate: string | null | undefined,
  todayIso: string,
): ScheduleDose[] {
  const ageMonths = ageInMonths(birthDate, todayIso);
  // A dose given today can carry tomorrow's date in a time zone further east.
  const tomorrow = todayIso && addToIso(todayIso, 0, 1);
  const givenByCode = new Map<string, Immunization[]>();
  for (const r of records) {
    const arr = givenByCode.get(r.vaccine_code) ?? [];
    arr.push(r);
    givenByCode.set(r.vaccine_code, arr);
  }
  const out: ScheduleDose[] = [];
  for (const vaccine of VACCINES) {
    const given = (givenByCode.get(vaccine.code) ?? []).slice().sort((a, b) =>
      (a.given_on ?? "") < (b.given_on ?? "") ? -1 : 1,
    );
    // A dose_number the recorder supplied is EVIDENCE; positional order is a fallback for
    // imported rows that carry none. Matching purely by position credited dose 1 for a record
    // explicitly labelled dose 3. First writer wins on a duplicated number, except that a dated
    // record replaces an undated one: they sort first, and are the same dose with less known.
    const byNumber = new Map<number, Immunization>();
    const unnumbered: Immunization[] = [];
    for (const r of given) {
      const held = r.dose_number != null ? byNumber.get(r.dose_number) : undefined;
      if (r.dose_number != null && (!held || (!held.given_on && r.given_on))) byNumber.set(r.dose_number, r);
      else unnumbered.push(r);
    }
    let nextUnnumbered = 0;
    const startClosed =
      !!birthDate && vaccine.lastStartDays != null && todayIso > addToIso(birthDate, 0, vaccine.lastStartDays);
    const lastOpenDay =
      birthDate && vaccine.maxMonths != null
        ? addToIso(birthDate, vaccine.maxMonths, vaccine.openOnMaxDay ? 0 : -1)
        : null;
    /** The latest day an earlier dose was given. */
    let lastGivenOn: string | null = null;
    /** `lastGivenOn`, or for a missing dose the first day it could be given. */
    let previousOn: string | null = null;
    let previousGiven = false;
    let afterBooked = false;
    vaccine.doses.forEach((dose) => {
      // A repeating vaccine is as current as its latest dose, whatever number that carries.
      let rec = vaccine.recurring ? given[given.length - 1] : byNumber.get(dose.dose);
      if (!rec && nextUnnumbered < unnumbered.length) rec = unnumbered[nextUnnumbered++];
      const spacedOn = previousOn && spacedFrom(dose, previousOn, birthDate, todayIso);
      const byInterval = countsFromDoseBefore(dose);
      const byAge = !byInterval || !spacedOn;
      let status: DoseStatus;
      // A dose that was actually given is a fact, and it outranks any catalog window.
      if (rec) status = vaccine.recurring && !rec.given_on ? "date_unknown" : "given";
      else if (ageMonths == null) status = "unknown";
      else if ((lastOpenDay && todayIso > lastOpenDay) || (startClosed && (dose.dose === 1 || !given.length)))
        status = "not_applicable";
      else if (byAge && ageMonths < dose.months) status = "upcoming";
      else if (ageMonths >= ADULT_AGE_MONTHS) status = "no_record";
      else if (afterBooked) status = "upcoming";
      // Closed too when the wait would only end after the routine window has.
      else if (lastOpenDay && spacedOn && spacedOn > lastOpenDay) status = "not_applicable";
      else if (spacedOn && todayIso < spacedOn) status = "upcoming";
      else if (byInterval && !spacedOn) status = previousGiven ? "due" : "upcoming";
      else if (
        (byAge && ageMonths < dose.months + OVERDUE_GRACE_MONTHS) ||
        (spacedOn && todayIso < addToIso(spacedOn, OVERDUE_GRACE_MONTHS))
      )
        status = "due";
      else status = "overdue";
      out.push({ vaccine, dose, status, givenOn: rec?.given_on ?? null, spacedOn, afterBooked });
      // A date before birth is a typing mistake, so nothing is counted from it.
      if (rec?.given_on && rec.given_on >= (birthDate ?? "") && rec.given_on <= tomorrow) {
        lastGivenOn = later(rec.given_on, lastGivenOn ?? "");
        previousOn = lastGivenOn;
      } else previousOn = spacedOn && !rec ? later(spacedOn, todayIso) : spacedOn;
      previousGiven = !!rec;
      if (rec?.given_on) afterBooked = rec.given_on > tomorrow;
    });
  }
  return out;
}

export interface ImmunizationSummary {
  /** Records the person actually HAS — what the "Recorded" tile shows. */
  recorded: number;
  /** Catalog doses the schedule managed to credit. A different, smaller number by design. */
  given: number;
  due: number;
  overdue: number;
}

/**
 * `records` is passed as well as the schedule because "Recorded" is a count of what the person
 * actually has, not of what the curated catalog managed to credit. Counting credited schedule
 * rows put "0 Recorded" above four recorded doses — a code the catalog does not carry,
 * or a fourth dose of a three-dose series, contributes nothing to `given`.
 */
export function summarize(
  schedule: ScheduleDose[],
  records: Immunization[],
): ImmunizationSummary {
  return {
    recorded: records.length,
    given: schedule.filter((s) => s.status === "given" || s.status === "date_unknown").length,
    due: schedule.filter((s) => s.status === "due").length,
    overdue: schedule.filter((s) => s.status === "overdue").length,
  };
}

export const STATUS_LABEL: Record<DoseStatus, string> = {
  given: "Given",
  date_unknown: "Given, date unknown",
  no_record: "No record",
  due: "Due now",
  overdue: "Overdue",
  upcoming: "Upcoming",
  unknown: "Age not recorded",
  not_applicable: "Not in the routine schedule",
};

/** A row's status in words: a dose recorded without a date says so, whatever its status. */
export function doseStatusLabel(s: ScheduleDose): string {
  return s.status === "given" && !s.givenOn ? STATUS_LABEL.date_unknown : STATUS_LABEL[s.status];
}

/**
 * The day a dose falls due: the birth date plus its age in calendar months, held to the end of a
 * shorter month, or the day its interval after the dose before allows (`spacedOn`) when that is
 * later. A "+" dose goes by the interval alone. Null unless the dose is upcoming, due or overdue:
 * an adult's "No record" is not a missed dose, so it never gets a date. Null too for a repeating
 * vaccine, for a "+" dose with no dated dose before it, and after a dose dated in the future.
 * TWIN: Android/iOS.
 */
export function doseDueOn(s: ScheduleDose, birthDate: string | null | undefined): string | null {
  if (!birthDate || !["upcoming", "due", "overdue"].includes(s.status)) return null;
  if (s.vaccine.recurring || s.afterBooked) return null;
  if (countsFromDoseBefore(s.dose)) return s.spacedOn;
  const day = addToIso(birthDate, s.dose.months);
  return s.spacedOn && s.spacedOn > day ? s.spacedOn : day;
}

/** The one dose to have next: the earliest one overdue or due, else the earliest upcoming one, by
 *  due date (catalog order on a tie). A dose with a due date comes before one without, whose place
 *  in the order is only a guess from its usual age. TWIN: Android/iOS `nextDose`. */
export function nextDose(schedule: ScheduleDose[], birthDate: string | null | undefined): ScheduleDose | null {
  const missing = schedule.filter((s) => s.status === "overdue" || s.status === "due");
  const now = missing.length ? missing : schedule.filter((s) => s.status === "upcoming");
  const dated = now.filter((s) => doseDueOn(s, birthDate));
  if (dated.length) return dated.reduce((a, b) => (doseDueOn(b, birthDate)! < doseDueOn(a, birthDate)! ? b : a));
  return now.length ? now.reduce((a, b) => (b.dose.months < a.dose.months ? b : a)) : null;
}

/** A row's age band, with its due date when it has one: "4–6 years · due 14/03/2027". TWIN: Android/iOS. */
export function doseTiming(s: ScheduleDose, birthDate: string | null | undefined): string {
  const due = doseDueOn(s, birthDate);
  return due ? `${s.dose.label} · due ${formatDate(due)}` : s.dose.label;
}

/** "Next: <vaccine> dose 2, due 14/03/2027"; a one-dose vaccine has no number, and a dose
 *  without a due date shows none. Null when nothing is to come. TWIN: Android/iOS. */
export function nextDoseLine(schedule: ScheduleDose[], birthDate: string | null | undefined): string | null {
  const s = nextDose(schedule, birthDate);
  if (!s) return null;
  const due = doseDueOn(s, birthDate);
  return `Next: ${s.vaccine.name}${s.vaccine.doses.length > 1 ? ` dose ${s.dose.dose}` : ""}${due ? `, due ${formatDate(due)}` : ""}`;
}

/** Who gave a recorded dose, its lot and its site, when known. TWIN: Android/iOS `doseDetails`. */
export function doseDetails(im: Immunization): string {
  return [im.provider, im.lot ? `lot ${im.lot}` : null, im.site].filter(Boolean).join(" · ");
}

/** The action on a "No record" row: saves the dose with no date. TWIN: Android/iOS. */
export const HAD_IT_DATE_UNKNOWN = "I've had this, date unknown";
