import { describe, expect, it } from "vitest";
import { birthYearProblem, deceasedMinFor, lifeDatesProblem } from "@/lib/lifeDates";

// The add/edit person forms let impossible life dates through to
// the server. This assist mirrors the server's rules (app/services/life_dates.py life_date_errors, pinned
// by tests/test_member_integrity.py) so the form can say what's wrong before Save. A fixed
// reference date keeps the table independent of the day it runs.
const TODAY = "2026-09-25";

const blank = {
  birthDate: "",
  birthYear: "",
  deceased: false,
  deceasedOn: "",
  deceasedApproximate: false,
  today: TODAY,
};

const FUTURE_BIRTH_YEAR = "Birth year can't be in the future.";
const FUTURE_BIRTH_DATE = "Date of birth can't be in the future.";
const TOO_OLD =
  "This person would be over 120 years old. Mark them as deceased or correct when they were born.";
const FUTURE_DEATH = "Date of passing can't be in the future.";
const BEFORE_BIRTH = "Date of passing can't be before the date of birth.";

describe("lifeDatesProblem", () => {
  it.each([
    ["a future birth year", { birthYear: "2028" }, "birth_year", FUTURE_BIRTH_YEAR],
    ["a future birth date", { birthDate: "2026-10-25" }, "birth_date", FUTURE_BIRTH_DATE],
    ["a living person born too long ago", { birthYear: "1850" }, "birth_year", TOO_OLD],
    [
      "a living person with an exact birth too long ago",
      { birthDate: "1905-12-31", birthYear: "1905" },
      "birth_date",
      TOO_OLD,
    ],
    [
      "a future date of passing",
      { deceased: true, deceasedOn: "2026-10-25" },
      "deceased_on",
      FUTURE_DEATH,
    ],
    [
      "death before an exact birth",
      { birthDate: "2000-01-01", birthYear: "2000", deceased: true, deceasedOn: "1990-01-01" },
      "deceased_on",
      BEFORE_BIRTH,
    ],
    [
      "a year-only birth after an (approximate) death",
      { birthYear: "1960", deceased: true, deceasedOn: "1959-12-31", deceasedApproximate: true },
      "deceased_on",
      BEFORE_BIRTH,
    ],
    [
      "an EXACT death earlier in the birth year",
      { birthDate: "1950-06-01", deceased: true, deceasedOn: "1950-03-01" },
      "deceased_on",
      BEFORE_BIRTH,
    ],
  ] as const)("flags %s", (_label, input, field, message) => {
    expect(lifeDatesProblem({ ...blank, ...input })).toEqual({ field, message });
  });

  it.each([
    ["nothing entered", {}],
    [
      "an APPROXIMATE death earlier in the birth year (only the year is known)",
      { birthDate: "1950-06-01", deceased: true, deceasedOn: "1950-03-01", deceasedApproximate: true },
    ],
    [
      "a year-only birth with an approximate death in the same year",
      { birthYear: "1950", deceased: true, deceasedOn: "1950-06-01", deceasedApproximate: true },
    ],
    [
      "born and died on the same day",
      { birthDate: "1990-04-12", deceased: true, deceasedOn: "1990-04-12" },
    ],
    ["a living person born 120 years ago", { birthYear: "1906" }],
    ["a year still being typed", { birthYear: "19" }],
    ["a date still being typed", { birthDate: "0019-05-01", birthYear: "0019" }],
    ["a deceased person born long ago", { birthYear: "1850", deceased: true }],
    ["born today", { birthDate: TODAY, birthYear: "2026" }],
    ["died today", { birthYear: "1940", deceased: true, deceasedOn: TODAY }],
    [
      "a stale date of passing on someone marked alive",
      { birthDate: "2001-01-01", deceased: false, deceasedOn: "2000-01-01" },
    ],
    ["a deceased person with no date of passing", { birthYear: "1940", deceased: true }],
  ] as const)("accepts %s", (_label, input) => {
    expect(lifeDatesProblem({ ...blank, ...input })).toBeNull();
  });

  it("reports the first problem only, in the server's order", () => {
    expect(
      lifeDatesProblem({
        ...blank,
        birthYear: "2030",
        birthDate: "2030-01-01",
        deceased: true,
        deceasedOn: "2029-01-01",
      }),
    ).toEqual({ field: "birth_year", message: FUTURE_BIRTH_YEAR });
    expect(
      lifeDatesProblem({ ...blank, birthDate: "2030-01-01", deceased: true, deceasedOn: "2031-01-01" }),
    ).toEqual({ field: "birth_date", message: FUTURE_BIRTH_DATE });
    expect(
      lifeDatesProblem({ ...blank, birthYear: "1950", deceased: true, deceasedOn: "2031-01-01" }),
    ).toEqual({ field: "deceased_on", message: FUTURE_DEATH });
  });
});

describe("deceasedMinFor", () => {
  const min = (birthDate: string, birthYear: string, deceasedApproximate: boolean) =>
    deceasedMinFor({ birthDate, birthYear, deceasedApproximate });

  it("starts at the birth, at the precision it is known", () => {
    expect(min("1950-06-01", "1950", false)).toBe("1950-06-01");
    expect(min("", "1950", false)).toBe("1950-01-01");
    expect(min("", "", false)).toBeUndefined();
  });

  it("lets an approximate date fall anywhere in the birth year", () => {
    expect(min("1950-06-01", "1950", true)).toBe("1950-01-01");
    expect(min("", "", true)).toBeUndefined();
  });
});

describe("birthYearProblem", () => {
  it.each(["", "1850", "1990", "2026"])("accepts %j", (year) => {
    expect(birthYearProblem(year, TODAY)).toBeNull();
  });
  it.each(["199", "1849", "19900", "1e3", "-1990"])("asks for a whole year instead of %j", (year) => {
    expect(birthYearProblem(year, TODAY)).toBe("Enter a year from 1850 on, like 1990.");
  });
  it("refuses a future year", () => {
    expect(birthYearProblem("2027", TODAY)).toBe(FUTURE_BIRTH_YEAR);
  });
});
