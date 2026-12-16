/**
 * Vaccine catalog + recommended schedule + due/overdue logic — client-side reference data
 * (a curated subset of the routine CDC/childhood + adolescent + adult schedule). The backend
 * stores administered doses (Tier-0 code/dose/date); "due / overdue / up-to-date" is derived
 * here from the member's date of birth + those doses, so the server never needs the schedule.
 *
 * TWIN: Android `ui/ImmunizationsScreen.kt` ports this (catalog + schedule + status math) —
 * keep both in sync. This is a *curated* schedule for tracking convenience, NOT medical advice;
 * always follow your clinician + national schedule.
 */
import type { Immunization } from "@/lib/types";

export type VaccineCategory = "childhood" | "adolescent" | "adult";

export interface VaccineDose {
  dose: number;
  /** Recommended age in months for this dose (0 = birth). */
  months: number;
  label: string; // human age label, e.g. "2 months", "4–6 years"
}

export interface Vaccine {
  code: string;
  name: string;
  category: VaccineCategory;
  /** True for vaccines given on a repeating basis (e.g. flu) rather than a fixed series. */
  recurring?: boolean;
  /**
   * Age in months past which the ROUTINE schedule no longer applies; undefined = open-ended.
   * Without it, `ageMonths >= dose.months + grace` stays true forever and a 47-year-old is
   * told he is overdue for rotavirus. Catch-up schedules are deliberately out of
   * scope — this catalog is a tracking convenience, not medical advice.
   *
   * CLINICAL REFERENCE DATA. These values are a routine-schedule default pending clinical
   * review (tracked as an issue); the tests assert behaviour, never the numbers, so any one
   * of them can be corrected without breaking the suite. Keep them identical across the
   * Android/iOS twins.
   */
  maxMonths?: number;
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
      { dose: 2, months: 1, label: "1–2 months" },
      { dose: 3, months: 6, label: "6–18 months" },
    ],
  },
  {
    code: "rv",
    name: "Rotavirus",
    category: "childhood",
    maxMonths: 8, // never started after 15 weeks; the series is never given past 8 months
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months" },
      { dose: 3, months: 6, label: "6 months" },
    ],
  },
  {
    code: "dtap",
    name: "DTaP (diphtheria, tetanus, pertussis)",
    category: "childhood",
    maxMonths: Y(7), // DTaP is for under-7s; Tdap covers older
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months" },
      { dose: 3, months: 6, label: "6 months" },
      { dose: 4, months: 15, label: "15–18 months" },
      { dose: 5, months: Y(4), label: "4–6 years" },
    ],
  },
  {
    code: "hib",
    name: "Hib (Haemophilus influenzae b)",
    category: "childhood",
    maxMonths: 60, // routine series ends at 59 months
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months" },
      { dose: 3, months: 12, label: "12–15 months" },
    ],
  },
  {
    code: "pcv",
    name: "Pneumococcal (PCV)",
    category: "childhood",
    maxMonths: 60, // routine PCV series ends at 59 months
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months" },
      { dose: 3, months: 6, label: "6 months" },
      { dose: 4, months: 12, label: "12–15 months" },
    ],
  },
  {
    code: "ipv",
    name: "Polio (IPV)",
    category: "childhood",
    maxMonths: Y(19), // routine childhood series, catch-up through 18
    doses: [
      { dose: 1, months: 2, label: "2 months" },
      { dose: 2, months: 4, label: "4 months" },
      { dose: 3, months: 6, label: "6–18 months" },
      { dose: 4, months: Y(4), label: "4–6 years" },
    ],
  },
  {
    code: "mmr",
    name: "MMR (measles, mumps, rubella)",
    category: "childhood",
    doses: [
      { dose: 1, months: 12, label: "12–15 months" },
      { dose: 2, months: Y(4), label: "4–6 years" },
    ],
  },
  {
    code: "varicella",
    name: "Varicella (chickenpox)",
    category: "childhood",
    doses: [
      { dose: 1, months: 12, label: "12–15 months" },
      { dose: 2, months: Y(4), label: "4–6 years" },
    ],
  },
  {
    code: "hepa",
    name: "Hepatitis A",
    category: "childhood",
    maxMonths: Y(19), // routine childhood series, catch-up through 18
    doses: [
      { dose: 1, months: 12, label: "12–23 months" },
      { dose: 2, months: 18, label: "+6 months later" },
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
      { dose: 2, months: Y(11) + 6, label: "+6–12 months" },
    ],
  },
  {
    code: "menacwy",
    name: "Meningococcal (MenACWY)",
    category: "adolescent",
    maxMonths: Y(24), // routine series ends at 23
    doses: [
      { dose: 1, months: Y(11), label: "11–12 years" },
      { dose: 2, months: Y(16), label: "16 years" },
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

/** Age in whole months on `today` (ISO), or null if no DOB. */
export function ageInMonths(birthDate: string | null | undefined, todayIso: string): number | null {
  if (!birthDate) return null;
  const b = new Date(`${birthDate}T00:00:00`);
  const t = new Date(`${todayIso}T00:00:00`);
  let months = (t.getFullYear() - b.getFullYear()) * 12 + (t.getMonth() - b.getMonth());
  if (t.getDate() < b.getDate()) months -= 1;
  return Math.max(0, months);
}

export type DoseStatus =
  | "given"
  | "due"
  | "overdue"
  | "upcoming"
  /** No date of birth, so nothing about timing can be derived. */
  | "unknown"
  /**
   * The routine window for this vaccine has closed for this person. Spelled the same as the
   * sibling `ScreeningState` so the two schedule-style features share one vocabulary and the
   * viewer's `filter(row => row.state !== "not_applicable")` idiom transfers unchanged.
   */
  | "not_applicable";

export interface ScheduleDose {
  vaccine: Vaccine;
  dose: VaccineDose;
  status: DoseStatus;
  givenOn: string | null;
}

const OVERDUE_GRACE_MONTHS = 1;

/**
 * Resolve every catalog dose to a status for one member, given their age (months) + the doses
 * already recorded. A dose is `given` if a matching record exists, else `due`/`overdue`/
 * `upcoming` by age, `not_applicable` once the vaccine's routine window has closed, and
 * `unknown` when there is no date of birth to reason from.
 *
 * Every catalog dose gets a row, always — an aged-out one carries `not_applicable` and the
 * SCREENS drop it, so the maths stays total and only the rendering is filtered.
 */
export function scheduleStatus(
  records: Immunization[],
  ageMonths: number | null,
): ScheduleDose[] {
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
    // explicitly labelled dose 3. First writer wins on a duplicated number.
    const byNumber = new Map<number, Immunization>();
    const unnumbered: Immunization[] = [];
    for (const r of given) {
      if (r.dose_number != null && !byNumber.has(r.dose_number)) byNumber.set(r.dose_number, r);
      else unnumbered.push(r);
    }
    let nextUnnumbered = 0;
    const agedOut =
      ageMonths != null && vaccine.maxMonths != null && ageMonths > vaccine.maxMonths;
    vaccine.doses.forEach((dose) => {
      let rec = byNumber.get(dose.dose);
      if (!rec && nextUnnumbered < unnumbered.length) rec = unnumbered[nextUnnumbered++];
      let status: DoseStatus;
      // A dose that was actually given is a fact, and it outranks any catalog window.
      if (rec) status = "given";
      else if (ageMonths == null) status = "unknown";
      else if (agedOut) status = "not_applicable";
      else if (ageMonths >= dose.months + OVERDUE_GRACE_MONTHS) status = "overdue";
      else if (ageMonths >= dose.months) status = "due";
      else status = "upcoming";
      out.push({ vaccine, dose, status, givenOn: rec?.given_on ?? null });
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
    given: schedule.filter((s) => s.status === "given").length,
    due: schedule.filter((s) => s.status === "due").length,
    overdue: schedule.filter((s) => s.status === "overdue").length,
  };
}

export const STATUS_LABEL: Record<DoseStatus, string> = {
  given: "Given",
  due: "Due now",
  overdue: "Overdue",
  upcoming: "Upcoming",
  unknown: "Age not recorded",
  not_applicable: "Not in the routine schedule",
};
