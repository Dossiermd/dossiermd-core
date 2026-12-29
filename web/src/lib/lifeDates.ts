// Life-date sanity checks for the add/edit person forms.
//
// Assist twin of app/services/life_dates.py `life_date_errors` — same rules, same messages — so a form
// can say what's wrong before Save. The SERVER is the guard (it refuses these with a 422); this
// only saves a round trip. Differences, both deliberate: `today` is the caller's local date (the
// server allows UTC today + 1 day for callers ahead of UTC), and only the FIRST problem is
// reported, in the server's order. Pure and import-free (a viewer build input).
// TWINS: Android ui/LifeDates.kt, iOS UI/LifeDates.swift.
//
// Dates are `YYYY-MM-DD` strings compared as strings; "" means not entered.

export type LifeDateField = "birth_year" | "birth_date" | "deceased_on";

export interface LifeDatesProblem {
  field: LifeDateField;
  message: string;
}

const MAX_LIVING_AGE_YEARS = 120;

export function lifeDatesProblem(v: {
  birthDate: string;
  birthYear: string;
  deceased: boolean;
  deceasedOn: string;
  deceasedApproximate: boolean;
  today: string;
}): LifeDatesProblem | null {
  const birthYear = v.birthYear ? Number(v.birthYear) : null;
  if (birthYear != null && birthYear > Number(v.today.slice(0, 4))) {
    return { field: "birth_year", message: "Birth year can't be in the future." };
  }
  if (v.birthDate && v.birthDate > v.today) {
    return { field: "birth_date", message: "Date of birth can't be in the future." };
  }
  // Only a whole typed year: "19" (or a date field's "0019") on the way to "1990" is not one yet.
  const born = v.birthDate ? v.birthDate.slice(0, 4) : v.birthYear;
  if (
    !v.deceased &&
    /^[1-9]\d{3}$/.test(born) &&
    Number(born) < Number(v.today.slice(0, 4)) - MAX_LIVING_AGE_YEARS
  ) {
    return {
      field: v.birthDate ? "birth_date" : "birth_year",
      message: `This person would be over ${MAX_LIVING_AGE_YEARS} years old. Mark them as deceased or correct when they were born.`,
    };
  }
  // Death checks only for someone marked deceased: a stale date of passing left on a person
  // marked alive again must never block an edit.
  if (!v.deceased || !v.deceasedOn) return null;
  if (v.deceasedOn > v.today) {
    return { field: "deceased_on", message: "Date of passing can't be in the future." };
  }
  // Compare at the coarsest precision the data has: an approximate date of passing is only its
  // year, so an approximate death earlier in the birth year is possible.
  const deathYear = Number(v.deceasedOn.slice(0, 4));
  const beforeBirth =
    (birthYear != null && deathYear < birthYear) ||
    (!!v.birthDate &&
      (v.deceasedApproximate
        ? deathYear < Number(v.birthDate.slice(0, 4))
        : v.deceasedOn < v.birthDate));
  return beforeBirth
    ? { field: "deceased_on", message: "Date of passing can't be before the date of birth." }
    : null;
}

/** The earliest date of passing the picker offers. An approximate one is only its year, so it
 *  may fall earlier in the birth year. */
export function deceasedMinFor(v: {
  birthDate: string;
  birthYear: string;
  deceasedApproximate: boolean;
}): string | undefined {
  const birth = v.birthDate || (v.birthYear ? `${v.birthYear}-01-01` : undefined);
  return v.deceasedApproximate && birth ? `${birth.slice(0, 4)}-01-01` : birth;
}

/** What's wrong with a living person's typed birth year on its own, or null ("" is fine: not entered). The
 *  server takes no living person older than that. Twins: Android ui/OnboardingScreens.kt and iOS
 *  Screens/Onboarding.swift `birthYearOk`. */
export function birthYearProblem(birthYear: string, today: string): string | null {
  if (birthYear === "") return null;
  const oldest = Number(today.slice(0, 4)) - MAX_LIVING_AGE_YEARS;
  if (!/^\d{4}$/.test(birthYear) || Number(birthYear) < oldest) {
    return `Enter a year from ${oldest} on, like 1990.`;
  }
  return Number(birthYear) > Number(today.slice(0, 4)) ? "Birth year can't be in the future." : null;
}
