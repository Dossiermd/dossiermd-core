/**
 * Ages and lifespans — the ONE definition for every surface that shows either: the People
 * directory, the person header, the percentile inputs on Measurements, the physician report
 * header (share links + the offline viewer's Report section) and the offline viewer. The
 * emergency card shows the recorded birth instead (`emergencyCard.ts` `birthIdentityLine`).
 * Before this, five hand-rolled copies subtracted from today and ignored death, so a woman born
 * 1938 who died in 2020 read "88", and a birth YEAR read as an exact age.
 *
 * Rules: a deceased person is measured at `deceased_on` (approximate when that date is), and
 * has no age without one — never today's; a birth year alone gives an approximate age ("about
 * 77"); an unknown birth, or one after the reference date, gives none (callers say "Age
 * unknown", never invent one).
 *
 * Pure and import-free: a viewer build input. String-date arithmetic on `YYYY-MM-DD`, so no
 * timezone can shift a birthday; callers pass "today" (`today()` from `@/lib/utils`).
 *
 * TWINS: ages ↔ Android `ui/Percentiles.kt memberAgeYears` ↔ iOS `UI/Percentiles.swift
 * memberAgeYears` — the one native age helper (the person page, the People cards and the BMI gate
 * read it), measured at death like this one; whole years only, so the natives have no "about".
 * Pinned by `age.test.ts` ↔ `TwinLogicTest.kt` ↔ `TwinLogicTests.swift`. Lifespan ↔
 * Android `ui/Screens.kt memberSubtitle` ↔ iOS `Screens/DashboardScreen.swift memberSubtitle`
 * (lags; tracked as an issue).
 */

export interface LifeDates {
  birth_date?: string | null;
  birth_year?: number | null;
  is_deceased?: boolean | null;
  deceased_on?: string | null;
  deceased_on_approximate?: boolean | null;
}

export interface Age {
  years: number;
  approximate: boolean;
}

/** [year, "MM-DD"] of a `YYYY-MM-DD…` string, or null when it isn't one. */
function parts(iso: string | null | undefined): [number, string] | null {
  const m = /^(\d{4})-(\d{2}-\d{2})/.exec(iso ?? "");
  return m ? [Number(m[1]), m[2]] : null;
}

/** The day an age is measured on: today, or the date of death. Null for a deceased person whose
 *  date of death isn't recorded, who has no age. TWIN: Android/iOS `ageReferenceDay`. */
export function ageReferenceDay(p: LifeDates, todayIso: string): string | null {
  return (p.is_deceased ? p.deceased_on : todayIso) || null;
}

/** The line shown in place of a plan. TWIN: Android/iOS `hasDiedLine`. */
export const hasDiedLine = (name: string): string => `${name} has died.`;

/** Age in whole years at `todayIso` — or, for the deceased, at their death. */
export function ageInYears(p: LifeDates, todayIso: string): Age | null {
  const ref = parts(ageReferenceDay(p, todayIso));
  if (!ref) return null;
  const [refYear, refDay] = ref;
  const deathApprox = !!(p.is_deceased && p.deceased_on_approximate);
  const born = parts(p.birth_date);
  if (born) {
    // "MM-DD" compares as a string: a 29 Feb birthday is reached on 1 Mar in a non-leap year.
    const years = refYear - born[0] - (refDay < born[1] ? 1 : 0);
    return years >= 0 ? { years, approximate: deathApprox } : null;
  }
  if (p.birth_year == null) return null;
  const years = refYear - p.birth_year;
  return years >= 0 ? { years, approximate: true } : null;
}

/** "77" | "about 77". */
export function formatAge(a: Age): string {
  return a.approximate ? `about ${a.years}` : String(a.years);
}

/** A deceased person's lifespan: "1938–2020", "1938–~2020", "b. 1938", "d. 2020"; null for the
 *  living or when neither end is known. The born year falls back to `birth_date`'s year. */
export function lifespan(p: LifeDates): string | null {
  if (!p.is_deceased) return null;
  const born = p.birth_year ?? parts(p.birth_date)?.[0] ?? null;
  const diedYear = parts(p.deceased_on)?.[0];
  const died = diedYear != null ? `${p.deceased_on_approximate ? "~" : ""}${diedYear}` : null;
  if (born != null && died) return `${born}–${died}`;
  if (born != null) return `b. ${born}`;
  return died ? `d. ${died}` : null;
}
