import { describe, expect, it } from "vitest";
import { ageInYears, formatAge, lifespan } from "@/lib/age";

// every surface that shows an age or lifespan reads this ONE helper. A fixed reference date
// keeps these tests independent of the day they run.
const TODAY = "2026-09-25";

describe("ageInYears", () => {
  it("a deceased person's age stops at their death (1938–2020 is about 82, never 88)", () => {
    const iris = { birth_year: 1938, is_deceased: true, deceased_on: "2020-05-01" };
    expect(ageInYears(iris, TODAY)).toEqual({ years: 82, approximate: true });
    expect(ageInYears(iris, TODAY)?.years).not.toBe(88);
  });

  it("measures an exact birth date to the date of death", () => {
    const p = { birth_date: "1938-06-10", is_deceased: true, deceased_on: "2020-05-01" };
    expect(ageInYears(p, TODAY)).toEqual({ years: 81, approximate: false });
  });

  it("an approximate date of death makes the age approximate", () => {
    const p = {
      birth_date: "1938-06-10",
      is_deceased: true,
      deceased_on: "2020-07-01",
      deceased_on_approximate: true,
    };
    expect(ageInYears(p, TODAY)).toEqual({ years: 82, approximate: true });
  });

  it("a deceased person with no date of death has no age (not today's)", () => {
    expect(ageInYears({ birth_year: 1938, is_deceased: true, deceased_on: null }, TODAY)).toBeNull();
    expect(ageInYears({ birth_date: "1938-06-10", is_deceased: true }, TODAY)).toBeNull();
  });

  it("an exact birth date counts birthdays (day before / day of)", () => {
    const p = { birth_date: "1990-03-22" };
    expect(ageInYears(p, "2026-03-21")).toEqual({ years: 35, approximate: false });
    expect(ageInYears(p, "2026-03-22")).toEqual({ years: 36, approximate: false });
  });

  it("a 29 February birthday is reached on 1 March in a non-leap year", () => {
    const p = { birth_date: "2000-02-29" };
    expect(ageInYears(p, "2023-02-28")).toEqual({ years: 22, approximate: false });
    expect(ageInYears(p, "2023-03-01")).toEqual({ years: 23, approximate: false });
  });

  it("a birth year alone gives an approximate age", () => {
    expect(ageInYears({ birth_year: 1949 }, TODAY)).toEqual({ years: 77, approximate: true });
  });

  it("prefers the exact birth date over the birth year", () => {
    expect(ageInYears({ birth_date: "1949-12-01", birth_year: 1949 }, TODAY)).toEqual({
      years: 76,
      approximate: false,
    });
  });

  it("an unknown birth has no age", () => {
    expect(ageInYears({}, TODAY)).toBeNull();
    expect(ageInYears({ birth_date: null, birth_year: null }, TODAY)).toBeNull();
  });

  it("a birth after the reference date has no age", () => {
    expect(ageInYears({ birth_date: "2026-10-01" }, TODAY)).toBeNull();
    expect(ageInYears({ birth_year: 2027 }, TODAY)).toBeNull();
    expect(
      ageInYears({ birth_year: 1990, is_deceased: true, deceased_on: "1985-01-01" }, TODAY),
    ).toBeNull();
  });

  // The twin vectors. Same as Android TwinLogicTest `person_age_stops_at_death` / iOS
  // TwinLogicTests `testPersonAgeStopsAtDeath` (`memberAgeYears`, which the native person page
  // and People cards read). The natives return whole years only, so compare `.years`.
  it("measures the living at the reference day and the deceased at their death (native twins)", () => {
    const today = "2026-12-01";
    const years = (p: Parameters<typeof ageInYears>[0]) => ageInYears(p, today)?.years ?? null;
    expect(years({ birth_date: "1938-06-10" })).toBe(88);
    expect(years({ birth_year: 1938 })).toBe(88);
    expect(years({ birth_date: "1938-06-10", is_deceased: true, deceased_on: "2020-05-01" })).toBe(81);
    expect(years({ birth_year: 1938, is_deceased: true, deceased_on: "2020-05-01" })).toBe(82);
    expect(years({ birth_date: "1938-06-10", is_deceased: true, deceased_on: null })).toBeNull();
    expect(years({ birth_date: "2027-01-01" })).toBeNull();
    expect(years({ birth_year: 2027 })).toBeNull();
  });
});

describe("formatAge", () => {
  it("marks an approximate age and leaves an exact one bare", () => {
    expect(formatAge({ years: 77, approximate: false })).toBe("77");
    expect(formatAge({ years: 77, approximate: true })).toBe("about 77");
  });
});

describe("lifespan", () => {
  it("is null for the living", () => {
    expect(lifespan({ birth_year: 1949 })).toBeNull();
    expect(lifespan({ birth_year: 1949, is_deceased: false, deceased_on: "2020-01-01" })).toBeNull();
  });

  it("reads born–died for the deceased", () => {
    expect(lifespan({ birth_year: 1938, is_deceased: true, deceased_on: "2020-05-01" })).toBe(
      "1938–2020",
    );
  });

  it("marks an approximate year of death", () => {
    expect(
      lifespan({
        birth_year: 1938,
        is_deceased: true,
        deceased_on: "2020-01-01",
        deceased_on_approximate: true,
      }),
    ).toBe("1938–~2020");
  });

  it("falls back to the birth date's year when no birth year is stored", () => {
    expect(lifespan({ birth_date: "1938-06-10", is_deceased: true, deceased_on: "2020-05-01" })).toBe(
      "1938–2020",
    );
  });

  it("shows only the known end when the other is missing", () => {
    expect(lifespan({ birth_year: 1938, is_deceased: true })).toBe("b. 1938");
    expect(lifespan({ is_deceased: true, deceased_on: "2020-05-01" })).toBe("d. 2020");
    expect(
      lifespan({ is_deceased: true, deceased_on: "2020-01-01", deceased_on_approximate: true }),
    ).toBe("d. ~2020");
    expect(lifespan({ is_deceased: true })).toBeNull();
  });
});
