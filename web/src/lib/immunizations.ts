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
  /** Last month of the usual age range ("12–15 months" runs through 15), when it is not `months`. */
  throughMonths?: number;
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
    /** The same, for a first dose given at this age or later. */
    firstFromMonths?: number;
  };
  /** Shortest wait after the FIRST dose, on top of `after`. */
  afterFirst?: DoseWait;
  /** Not needed once two or more doses were given and every one was this brand. CLINICAL REFERENCE
   *  DATA from the CDC child notes (July 2025), pinned by the shared fixture's `brands`. */
  notAfterBrand?: string;
}

export interface DoseWait {
  weeks?: number;
  months?: number;
  /** Months after the wait ends at which the dose is overdue, 1 when not given. */
  overdueAfter?: number;
}

/** A dose that finishes its series, whatever doses are left. */
export interface CompletingDose {
  /** At least this many doses, this one included. */
  count: number;
  /** Given at this age or later. */
  fromMonths?: number;
  /** At least this long after the dose before it, when there is one. */
  gap: DoseWait;
  /** The first dose was given at this age or later. */
  firstFromMonths?: number;
  /** The first dose was given before this age. */
  firstBeforeMonths?: number;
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
   * told he is overdue for rotavirus. This catalog is a tracking convenience, not medical advice.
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
  /**
   * Any one of these finishes the series, so the doses not given are not needed. CLINICAL REFERENCE
   * DATA for a healthy child, from the CDC catch-up table and notes (ages 18 or younger, July 2025)
   * and the CDC's CDSi supporting data 4.66. Pinned by the shared fixture's `complete_when`.
   * https://www.cdc.gov/vaccines/hcp/imz-schedules/child-adolescent-catch-up.html
   * https://www.cdc.gov/iis/cdsi/index.html
   */
  completeWhen?: CompletingDose[];
  /** The brands to choose from where one of them changes which doses are needed. */
  brands?: string[];
  doses: VaccineDose[];
}

// Months helpers
const Y = (n: number) => n * 12;

/** Hib and PCV: one dose from `fromMonths`, two when both came after the first birthday, or a third
 *  dose after it. */
const completeAfterFirstBirthday = (fromMonths: number): CompletingDose[] => [
  { count: 1, fromMonths, gap: { weeks: 8 } },
  { count: 2, fromMonths: 12, gap: { weeks: 8 }, firstFromMonths: 12 },
  { count: 3, fromMonths: 12, gap: { weeks: 8 } },
];

export const VACCINES: Vaccine[] = [
  {
    code: "hepb",
    name: "Hepatitis B",
    category: "childhood",
    maxMonths: Y(19), // routine childhood series, catch-up through 18
    doses: [
      { dose: 1, months: 0, label: "Birth" },
      { dose: 2, months: 1, label: "1–2 months", throughMonths: 2, after: { weeks: 4 } },
      { dose: 3, months: 6, label: "6–18 months", throughMonths: 18, after: { weeks: 12 } }, // 8 weeks, and 16 after dose 1
    ],
  },
  {
    code: "rv",
    name: "Rotavirus",
    category: "childhood",
    maxMonths: 8, // the last dose is given by 8 months, 0 days
    openOnMaxDay: true,
    lastStartDays: 104, // 14 weeks, 6 days
    brands: ["Rotarix", "RotaTeq"],
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months", after: { weeks: 4 } },
      { dose: 3, months: 6, label: "6 months", after: { weeks: 4 }, notAfterBrand: "Rotarix" },
    ],
  },
  {
    code: "dtap",
    name: "DTaP (diphtheria, tetanus, pertussis)",
    category: "childhood",
    maxMonths: Y(7), // DTaP is for under-7s; Tdap covers older
    completeWhen: [{ count: 4, fromMonths: Y(4), gap: { months: 6 } }],
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months", after: { weeks: 4 } },
      { dose: 3, months: 6, label: "6 months", after: { weeks: 4 } },
      { dose: 4, months: 15, label: "15–18 months", throughMonths: 18, after: { months: 6 } },
      { dose: 5, months: Y(4), label: "4–6 years", throughMonths: Y(7) - 1, after: { months: 6 } },
    ],
  },
  {
    code: "hib",
    name: "Hib (Haemophilus influenzae b)",
    category: "childhood",
    maxMonths: 60, // routine series ends at 59 months
    completeWhen: completeAfterFirstBirthday(15),
    brands: ["PedvaxHIB"],
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months", after: { weeks: 4 }, late: { after: { weeks: 8 }, previousFromMonths: 12 } },
      { dose: 3, months: 6, label: "6 months", after: { weeks: 4 }, late: { after: { weeks: 8 }, fromMonths: 12, firstFromMonths: 7 }, notAfterBrand: "PedvaxHIB" },
      { dose: 4, months: 12, label: "12–15 months", throughMonths: 15, after: { weeks: 8 } },
    ],
  },
  {
    code: "pcv",
    name: "Pneumococcal (PCV)",
    category: "childhood",
    maxMonths: 60, // routine PCV series ends at 59 months
    completeWhen: completeAfterFirstBirthday(24),
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months", after: { weeks: 4 }, late: { after: { weeks: 8 }, previousFromMonths: 12 } },
      { dose: 3, months: 6, label: "6 months", after: { weeks: 4 }, late: { after: { weeks: 8 }, fromMonths: 12, previousFromMonths: 7 } },
      { dose: 4, months: 12, label: "12–15 months", throughMonths: 15, after: { weeks: 8 } },
    ],
  },
  {
    code: "ipv",
    name: "Polio (IPV)",
    category: "childhood",
    maxMonths: Y(19), // routine childhood series, catch-up through 18
    completeWhen: [{ count: 3, fromMonths: Y(4), gap: { months: 6 } }],
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months", after: { weeks: 4 } },
      { dose: 3, months: 6, label: "6–18 months", throughMonths: 18, after: { weeks: 4 }, late: { after: { months: 6 }, fromMonths: Y(4) } },
      { dose: 4, months: Y(4), label: "4–6 years", throughMonths: Y(7) - 1, after: { months: 6 } },
    ],
  },
  {
    code: "mmr",
    name: "MMR (measles, mumps, rubella)",
    category: "childhood",
    doses: [
      { dose: 1, months: 12, label: "12–15 months", throughMonths: 15 },
      { dose: 2, months: Y(4), label: "4–6 years", throughMonths: Y(7) - 1, after: { weeks: 4 } },
    ],
  },
  {
    code: "varicella",
    name: "Varicella (chickenpox)",
    category: "childhood",
    doses: [
      { dose: 1, months: 12, label: "12–15 months", throughMonths: 15 },
      { dose: 2, months: Y(4), label: "4–6 years", throughMonths: Y(7) - 1, after: { months: 3 }, late: { after: { weeks: 4 }, previousFromMonths: Y(13) } },
    ],
  },
  {
    code: "hepa",
    name: "Hepatitis A",
    category: "childhood",
    maxMonths: Y(19), // routine childhood series, catch-up through 18
    doses: [
      { dose: 1, months: 12, label: "12–23 months", throughMonths: 23 },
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
    doses: [{ dose: 1, months: Y(11), label: "11–12 years", throughMonths: Y(13) - 1 }],
  },
  {
    code: "hpv",
    name: "HPV",
    category: "adolescent",
    maxMonths: Y(27), // routine catch-up through 26
    completeWhen: [{ count: 2, gap: { months: 5 }, firstBeforeMonths: Y(15) }],
    doses: [
      { dose: 1, months: Y(11), label: "11–12 years", throughMonths: Y(13) - 1 },
      { dose: 2, months: Y(11) + 6, label: "+6–12 months, or 1–2 from age 15", after: { months: 6, overdueAfter: 7 }, late: { after: { weeks: 4, overdueAfter: 2 }, previousFromMonths: Y(15) } },
      { dose: 3, months: Y(15) + 6, label: "+6 months after dose 1", after: { weeks: 12 }, afterFirst: { months: 6 } },
    ],
  },
  {
    code: "menacwy",
    name: "Meningococcal (MenACWY)",
    category: "adolescent",
    maxMonths: Y(24), // routine series ends at 23
    completeWhen: [{ count: 1, fromMonths: Y(16), gap: { weeks: 8 } }],
    doses: [
      { dose: 1, months: Y(11), label: "11–12 years", throughMonths: Y(13) - 1 },
      { dose: 2, months: Y(16), label: "16 years", throughMonths: Y(17) - 1, after: { weeks: 8 } },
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

const addWait = (iso: string, w: DoseWait = {}) => addToIso(iso, w.months ?? 0, 7 * (w.weeks ?? 0));

/** The CDC counts a dose given up to four days before a minimum age or interval. */
const GRACE_DAYS = 4;

/** `days` in order, without a dose sooner than four weeks after the one before: records of one dose
 *  under different dates must not count twice. TWIN: Android/iOS. */
function distinctDoses(days: string[], graceOn: (day: string) => number = () => GRACE_DAYS): string[] {
  const doses: string[] = [];
  for (const day of days.slice().sort()) {
    const before = doses[doses.length - 1];
    if (!before || day >= addToIso(before, 0, 28 - graceOn(day))) doses.push(day);
  }
  return doses;
}

/** Whether doses given on `days`, and any `planned`, finish the series. A planned day gets no grace.
 *  TWIN: Android/iOS. */
function completes(vaccine: Vaccine, days: string[], birthDate: string, planned: string[] = []): boolean {
  const graceOn = (day: string) => (planned.includes(day) ? 0 : GRACE_DAYS);
  const reached = (day: string, from: string) => day >= addToIso(from, 0, -graceOn(day));
  const doses = distinctDoses([...days, ...planned], graceOn);
  return (vaccine.completeWhen ?? []).some((c) =>
    (c.firstFromMonths == null || (doses.length > 0 && reached(doses[0], addToIso(birthDate, c.firstFromMonths)))) &&
    (c.firstBeforeMonths == null || (doses.length > 0 && doses[0] < addToIso(birthDate, c.firstBeforeMonths))) &&
    doses.some((day, i) =>
      i + 1 >= c.count &&
      (c.fromMonths == null || reached(day, addToIso(birthDate, c.fromMonths))) &&
      (i === 0 || reached(day, addWait(doses[i - 1], c.gap)))),
  );
}

export type DoseStatus =
  | "given"
  /** A repeating vaccine (flu, COVID, Td) whose only record has no date: given at some point, but
   *  nothing says it is up to date. */
  | "date_unknown"
  /** An adult with no record of this dose. Many had it before anyone kept a record here, so its
   *  absence is not a missed dose. */
  | "no_record"
  /** The doses on record already finish the series, so this one is not needed. */
  | "not_needed"
  | "due"
  | "overdue"
  | "upcoming"
  /** No date of birth, so nothing about timing can be derived. */
  | "unknown"
  /**
   * The routine window for this vaccine has closed for this person, its series can no longer be
   * started (rotavirus), or a missing dose before it would finish the series at this age. Spelled
   * the same as the sibling `ScreeningState` so the two schedule-style features share one vocabulary and the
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

/** A dose counted from the dose before ("+6 months later"), not from an age. TWIN: Android/iOS. */
const countsFromDoseBefore = (dose: VaccineDose) => dose.label.startsWith("+");

/** From this age a dose that isn't on record reads "No record", never due or overdue. */
export const ADULT_AGE_MONTHS = Y(18);

/** The first day `dose` may follow a dose given on `previousOn` in a series begun on `firstOn`
 *  (null when an earlier dose has no date), and the day it is overdue by that wait. TWIN: Android/iOS. */
function spacedFrom(dose: VaccineDose, previousOn: string, firstOn: string | null, birthDate: string | null | undefined, todayIso: string) {
  const spaced = (wait: DoseWait | undefined, notBefore: string) => {
    const on = later(addWait(previousOn, wait), notBefore);
    return { on, overdueOn: addToIso(on, wait?.overdueAfter ?? 1) };
  };
  const earliest = dose.minMonths != null && birthDate ? addToIso(birthDate, dose.minMonths) : "";
  const usual = spaced(dose.after, later(earliest, dose.afterFirst && firstOn ? addWait(firstOn, dose.afterFirst) : ""));
  if (!dose.late || !birthDate) return usual;
  const { fromMonths, after, previousFromMonths, firstFromMonths } = dose.late;
  const lateFrom = fromMonths == null ? "" : addToIso(birthDate, fromMonths);
  if (
    (previousFromMonths != null && previousOn >= addToIso(birthDate, previousFromMonths)) ||
    (firstFromMonths != null && firstOn != null && firstOn >= addToIso(birthDate, firstFromMonths))
  )
    return spaced(after, lateFrom);
  // The age that counts is the one on the day the dose could be given.
  return lateFrom && later(usual.on, todayIso) >= lateFrom ? spaced(after, "") : usual;
}

/**
 * Resolve every catalog dose to a status for one person on `todayIso`, from their birth date and
 * the doses already recorded. A dose is `given` if a matching record exists (`date_unknown` for a
 * repeating vaccine recorded without a date), else `due`/`overdue`/`upcoming` by age, with
 * `no_record` in place of the first two for an adult, `not_applicable` once the vaccine's routine
 * window has closed, and `unknown` when there is no date of birth to reason from.
 *
 * Once the dated doses finish the series (`completeWhen`) the others are `not_needed`. A child's
 * missing dose is planned for its due day, or today when that has passed: if it would finish the
 * series, the ones after it are `not_applicable`. An undated dose never finishes anything.
 *
 * A dose also waits out its interval after the dose before (`spacedOn`), and is overdue only once
 * its usual age range has passed AND that wait ended a month ago. A "+" dose goes by the interval
 * alone; with no date to count from it is never overdue, and it stays upcoming until the dose before is on record.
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
    // A date before birth is a typing mistake and one in the future is only booked, so neither counts.
    const counts = (day: string | null | undefined): day is string =>
      !!day && day >= (birthDate ?? "") && day <= tomorrow;
    const givenDays = given.map((r) => r.given_on).filter(counts);
    const firstGivenOn: string | undefined = givenDays[0];
    const complete = !!birthDate && completes(vaccine, givenDays, birthDate);
    /** The records of the doses before the one looked at. */
    const earlier: Immunization[] = [];
    const brandSkips = (dose: VaccineDose) =>
      !!dose.notAfterBrand &&
      earlier.every((r) => r.brand === dose.notAfterBrand) &&
      distinctDoses(earlier.map((r) => r.given_on).filter(counts)).length >= 2;
    /** The day each missing dose so far could be given. */
    const plannedDays: string[] = [];
    let lastPlanned: string | null = null;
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
      const undated = earlier.some((r) => !r.given_on);
      const spaced = previousOn ? spacedFrom(dose, previousOn, undated ? null : (firstGivenOn ?? previousOn), birthDate, todayIso) : null;
      const spacedOn = spaced?.on ?? null;
      const byInterval = countsFromDoseBefore(dose);
      const byAge = !byInterval || !spacedOn;
      let status: DoseStatus;
      // A dose that was actually given is a fact, and it outranks any catalog window.
      if (rec) status = vaccine.recurring && !rec.given_on ? "date_unknown" : "given";
      else if (ageMonths == null) status = "unknown";
      else if (complete || brandSkips(dose)) status = "not_needed";
      else if ((lastOpenDay && todayIso > lastOpenDay) || (startClosed && (dose.dose === 1 || !given.length)))
        status = "not_applicable";
      else if (ageMonths < ADULT_AGE_MONTHS && completes(vaccine, givenDays, birthDate!, plannedDays)) status = "not_applicable";
      else if (byAge && ageMonths < dose.months) status = "upcoming";
      else if (ageMonths >= ADULT_AGE_MONTHS) status = "no_record";
      else if (afterBooked) status = "upcoming";
      // Closed too when the wait would only end after the routine window has.
      else if (lastOpenDay && spacedOn && spacedOn > lastOpenDay) status = "not_applicable";
      else if (spacedOn && todayIso < spacedOn) status = "upcoming";
      else if (byInterval && !spacedOn) status = previousGiven ? "due" : "upcoming";
      else if (
        (byAge && ageMonths <= (dose.throughMonths ?? dose.months)) ||
        (spaced && todayIso < spaced.overdueOn)
      )
        status = "due";
      else status = "overdue";
      out.push({ vaccine, dose, status, givenOn: rec?.given_on ?? null, spacedOn, afterBooked });
      if (!rec && birthDate && status !== "not_needed") {
        const dueDay = byInterval && lastPlanned ? "" : addToIso(birthDate, dose.months);
        const first = undated ? null : [...givenDays, ...plannedDays].sort()[0];
        const waited: string = lastPlanned ? spacedFrom(dose, lastPlanned, first, birthDate, todayIso).on : "";
        lastPlanned = later(later(dueDay, waited), todayIso);
        plannedDays.push(lastPlanned);
      }
      if (counts(rec?.given_on)) {
        lastPlanned = later(rec!.given_on!, lastPlanned ?? "");
        lastGivenOn = later(rec!.given_on!, lastGivenOn ?? "");
        previousOn = lastGivenOn;
      } else if (status !== "not_needed") previousOn = spacedOn && !rec ? later(spacedOn, todayIso) : spacedOn;
      previousGiven = !!rec;
      if (rec) earlier.push(rec);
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
  not_needed: "Not needed",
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
 * an adult's "No record" is not a missed dose, so it never gets a date, nor does one not needed.
 * Null too for a repeating vaccine, for a "+" dose with no dated dose before it, and after a dose dated in the future.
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

/** A recorded dose's brand, who gave it, its lot and its site, when known. TWIN: Android/iOS `doseDetails`. */
export function doseDetails(im: Immunization): string {
  return [im.brand, im.provider, im.lot ? `lot ${im.lot}` : null, im.site].filter(Boolean).join(" · ");
}

/** The brand choice that stores no brand. TWIN: Android/iOS. */
export const NO_BRAND = "Not sure or another brand";

/** The action on a "No record" row: saves the dose with no date. TWIN: Android/iOS. */
export const HAD_IT_DATE_UNKNOWN = "I've had this, date unknown";
