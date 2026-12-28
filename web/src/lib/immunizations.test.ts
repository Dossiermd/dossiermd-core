import { describe, expect, it } from "vitest";

import fixture from "../../../tests/fixtures/immunization_schedule_v1.json";
import { hasDiedLine } from "./age";
import type { Immunization } from "./types";
import { formatDate } from "./utils";
import {
  ADULT_AGE_MONTHS,
  ageInMonths,
  NO_BRAND,
  doseDetails,
  doseDueOn,
  doseStatusLabel,
  doseTiming,
  type DoseWait,
  HAD_IT_DATE_UNKNOWN,
  nextDose,
  nextDoseLine,
  scheduleStatus,
  STATUS_LABEL,
  summarize,
  VACCINE_BY_CODE,
  VACCINES,
  vaccineName,
} from "./immunizations";

// Minimal Immunization record; vaccine_code + dose_number + given_on drive status math.
function rec(
  vaccine_code: string,
  given_on: string | null = "2026-01-01",
  dose_number: number | null = null,
): Immunization {
  return {
    id: `${vaccine_code}-${given_on}-${dose_number}`,
    member_id: "m",
    vaccine_code,
    given_on,
    dose_number,
    lot: null,
    provider: null,
    site: null,
    notes: null,
  } as Immunization;
}

describe("catalog", () => {
  it("indexes every vaccine by code", () => {
    expect(Object.keys(VACCINE_BY_CODE).length).toBe(VACCINES.length);
    expect(VACCINE_BY_CODE.hepb.name).toBe("Hepatitis B");
    expect(VACCINE_BY_CODE.mmr.category).toBe("childhood");
  });

  it("uses the Y() helper for year-based doses", () => {
    // dtap dose 5 is 4 years = 48 months.
    const dtap = VACCINE_BY_CODE.dtap;
    expect(dtap.doses[4].months).toBe(48);
    // hpv dose 2 is Y(11) + 6 = 138 months.
    expect(VACCINE_BY_CODE.hpv.doses[1].months).toBe(11 * 12 + 6);
  });
});

describe("vaccineName", () => {
  it("returns the catalog name for a known code", () => {
    expect(vaccineName("influenza")).toBe("Influenza (flu)");
  });

  it("falls back to the raw code for an unknown vaccine", () => {
    expect(vaccineName("nope")).toBe("nope");
  });
});

/** The schedule on 27 December 2026 for someone born that many months before. */
const shared = (r: { code: string; given_on: string | null; dose: number; brand?: string }) =>
  ({ ...rec(r.code, r.given_on, r.dose), brand: r.brand });

const atAge = (records: Immunization[], months: number | null) =>
  scheduleStatus(records, months == null ? null : new Date(Date.UTC(2026, 11 - months, 27)).toISOString().slice(0, 10), "2026-12-27");

// TWIN: the same vectors run in Android ImmunizationScheduleTest.kt and iOS
// ImmunizationScheduleTests.swift.
describe("shared vectors", () => {
  it.each(fixture.ages)("age in months: $name", ({ months, today, birth_date }) => {
    expect(ageInMonths(birth_date, today)).toBe(months);
  });

  it("shares the wait after the dose before", () => {
    const wait = ({ overdueAfter, ...w }: DoseWait = {}) => ({ ...w, ...(overdueAfter != null && { overdue_after: overdueAfter }) });
    const waits = VACCINES.flatMap((v) => v.doses.filter((d) => d.after != null).map((d) => ({
      code: v.code, dose: d.dose, ...wait(d.after),
      ...(d.minMonths != null && { min_months: d.minMonths }),
      ...(d.late && {
        late: {
          ...wait(d.late.after),
          ...(d.late.fromMonths != null && { from_months: d.late.fromMonths }),
          ...(d.late.previousFromMonths != null && { previous_from_months: d.late.previousFromMonths }),
          ...(d.late.firstFromMonths != null && { first_from_months: d.late.firstFromMonths }),
        },
      }),
      ...(d.afterFirst && { after_first: wait(d.afterFirst) }),
    })));
    expect(waits).toEqual(fixture.intervals);
    // Every later dose of a series has one.
    expect(waits).toHaveLength(VACCINES.reduce((n, v) => n + v.doses.length - 1, 0));
  });

  it("shares the last month of each usual age range", () => {
    expect(VACCINES.flatMap((v) => v.doses.filter((d) => d.throughMonths != null)
      .map((d) => ({ code: v.code, dose: d.dose, months: d.throughMonths })))).toEqual(fixture.through_months);
  });

  it("shares the brands and the dose one of them makes unnecessary", () => {
    expect(VACCINES.filter((v) => v.brands).map((v) => {
      const dose = v.doses.find((d) => d.notAfterBrand);
      return { code: v.code, brands: v.brands, not_after: { dose: dose?.dose, brand: dose?.notAfterBrand } };
    })).toEqual(fixture.brands);
    expect(NO_BRAND).toBe(fixture.no_brand);
  });
  it("shares what finishes a series", () => {
    expect(VACCINES.flatMap((v) => (v.completeWhen ?? []).map((c) => ({
      code: v.code, count: c.count,
      ...(c.fromMonths != null && { from_months: c.fromMonths }),
      ...(c.gap.weeks != null && { gap_weeks: c.gap.weeks }),
      ...(c.gap.months != null && { gap_months: c.gap.months }),
      ...(c.firstFromMonths != null && { first_from_months: c.firstFromMonths }),
      ...(c.firstBeforeMonths != null && { first_before_months: c.firstBeforeMonths }),
    })))).toEqual(fixture.complete_when);
  });

  it.each(fixture.schedules)("$name", ({ birth_date, today, records, summary, expect: rows }) => {
    const recs = records.map(shared);
    const schedule = scheduleStatus(recs, birth_date, today);
    expect(summarize(schedule, recs)).toEqual(summary);
    for (const row of rows) {
      const s = schedule.find((x) => x.vaccine.code === row.code && x.dose.dose === row.dose)!;
      expect({ code: row.code, dose: row.dose, status: s.status, given_on: s.givenOn, label: doseStatusLabel(s) }).toEqual(row);
    }
  });

  it.each(fixture.due_dates)("due date: $name", ({ birth_date, today, records, code, dose, status, due_on }) => {
    const schedule = scheduleStatus(records.map(shared), birth_date, today);
    const s = schedule.find((x) => x.vaccine.code === code && x.dose.dose === dose)!;
    expect({ status: s.status, due_on: doseDueOn(s, birth_date) }).toEqual({ status, due_on });
  });

  it.each(fixture.next_doses)("next dose: $name", ({ birth_date, today, records, next }) => {
    const s = nextDose(scheduleStatus(records.map(shared), birth_date, today), birth_date);
    expect(s && { code: s.vaccine.code, dose: s.dose.dose }).toEqual(next);
  });

  it("shares the due-date copy, with dates in the account format", () => {
    const { birth_date, today, series, single, undated } = fixture.next_line;
    const shown = (text: string) => text.replace(/\{(.+)\}/, (_, day) => formatDate(day));
    for (const want of [series, single, undated]) {
      const s = scheduleStatus([], birth_date, today).filter((x) => x.vaccine.code === want.code && x.dose.dose === want.dose);
      expect(doseTiming(s[0], birth_date)).toBe(shown(want.timing));
      expect(nextDoseLine(s, birth_date)).toBe(shown(want.line));
    }
    expect(nextDoseLine([], birth_date)).toBeNull();
  });

  it.each(fixture.dose_details)("recorded dose details: $text", ({ text, ...fields }) => {
    expect(doseDetails({ ...rec("mmr"), ...fields })).toBe(text);
  });

  it("shares the adult age and the copy", () => {
    expect(ADULT_AGE_MONTHS).toBe(fixture.adult_age_months);
    expect(STATUS_LABEL).toEqual(fixture.labels);
    expect(HAD_IT_DATE_UNKNOWN).toBe(fixture.had_it_date_unknown);
    expect(hasDiedLine(fixture.has_died.name)).toBe(fixture.has_died.line);
  });
});

describe("scheduleStatus", () => {
  it("credits a recorded dose to its own dose_number", () => {
    // Rewritten. This used to be "marks recorded doses given, matching by count
    // regardless of dose_number" and pinned the bug as intended: a record explicitly labelled
    // dose 3 credited dose 1. The screen's own primary affordance writes dose_number
    // (`markGiven` sends `dose_number: s.dose.dose`), so ignoring it ticked the wrong row.
    const out = atAge([rec("hepb", "2026-01-01", 3)], 24);
    const hepb = out.filter((s) => s.vaccine.code === "hepb");
    expect(hepb[2].status).toBe("given");
    expect(hepb[2].givenOn).toBe("2026-01-01");
    expect(hepb[0].status).not.toBe("given");
  });

  it("falls back to order for records that carry no dose_number", () => {
    // Imported and archive-restored rows often have no dose_number at all, so the old
    // positional rule is still the fallback — just no longer the only rule.
    const out = atAge([rec("hepb", "2026-01-01"), rec("hepb", "2026-02-01")], 24);
    const hepb = out.filter((s) => s.vaccine.code === "hepb");
    expect(hepb[0].status).toBe("given");
    expect(hepb[1].status).toBe("given");
    // Third dose not recorded → derived by age (>= 6 + grace) → overdue.
    expect(hepb[2].status).toBe("overdue");
    expect(hepb[0].givenOn).toBe("2026-01-01");
  });

  it("does not let an unnumbered record take a slot a numbered one has claimed", () => {
    const out = atAge([rec("hepb", "2026-01-01", 3), rec("hepb", "2026-02-01")], 24);
    const hepb = out.filter((s) => s.vaccine.code === "hepb");
    expect(hepb[2].givenOn).toBe("2026-01-01");
    expect(hepb[0].givenOn).toBe("2026-02-01");
  });

  it("sorts multiple records by given_on so earliest maps to dose 1", () => {
    const out = atAge([rec("hepb", "2026-03-01"), rec("hepb", "2026-01-01")], 0);
    const hepb = out.filter((s) => s.vaccine.code === "hepb");
    expect(hepb[0].givenOn).toBe("2026-01-01");
    expect(hepb[1].givenOn).toBe("2026-03-01");
  });

  it("treats a null given_on as sorting first", () => {
    const out = atAge([rec("hepb", "2026-01-01"), rec("hepb", null)], 0);
    const hepb = out.filter((s) => s.vaccine.code === "hepb");
    expect(hepb[0].givenOn).toBeNull();
  });

  it("says the age is unknown rather than calling the whole schedule upcoming", () => {
    // Rewritten. This used to be "marks all non-recorded doses upcoming when age is
    // unknown". "Upcoming" is a claim about the future, and with no date of birth we cannot
    // make it — a 34-year-old was shown the entire infant schedule stamped UPCOMING. The
    // offline viewer already said so in words; the apps now agree with it.
    const out = atAge([], null);
    expect(out.every((s) => s.status === "unknown")).toBe(true);
    expect(out.some((s) => s.status === "upcoming")).toBe(false);
  });

  it("still credits a recorded dose when the age is unknown", () => {
    const out = atAge([rec("hepb", "2026-01-01", 1)], null);
    const hepb = out.filter((s) => s.vaccine.code === "hepb");
    expect(hepb[0].status).toBe("given");
    expect(hepb[1].status).toBe("unknown");
  });

  it("classifies due exactly at the recommended age (below the grace boundary)", () => {
    // rotavirus dose 1 at 2 months; at exactly 2 months, no grace exceeded → due.
    const out = atAge([], 2);
    const rv1 = out.find((s) => s.vaccine.code === "rv" && s.dose.dose === 1)!;
    expect(rv1.status).toBe("due");
  });

  it("classifies overdue once the 1-month grace is exceeded", () => {
    // rotavirus dose 1 at 2 months + 1 grace = 3 → overdue at age 3.
    const out = atAge([], 3);
    const rv1 = out.find((s) => s.vaccine.code === "rv" && s.dose.dose === 1)!;
    expect(rv1.status).toBe("overdue");
  });

  it("classifies upcoming below the recommended age", () => {
    // rotavirus dose 1 at 2 months; at age 1 → upcoming.
    const out = atAge([], 1);
    const rv1 = out.find((s) => s.vaccine.code === "rv" && s.dose.dose === 1)!;
    expect(rv1.status).toBe("upcoming");
  });

  it("marks a dose given even before its recommended age", () => {
    // hepb dose given at age 0 → given (record wins over age math).
    const out = atAge([rec("hepb")], 0);
    const hepb1 = out.find((s) => s.vaccine.code === "hepb" && s.dose.dose === 1)!;
    expect(hepb1.status).toBe("given");
  });

  it("emits one entry per catalog dose", () => {
    const totalDoses = VACCINES.reduce((n, v) => n + v.doses.length, 0);
    expect(atAge([], 0)).toHaveLength(totalDoses);
    // Still one row per dose for an adult: an aged-out dose carries `not_applicable` and the
    // SCREENS drop it, so the maths stays total and only the rendering is filtered.
    expect(atAge([], 47 * 12)).toHaveLength(totalDoses);
  });

  it("closes an infant series instead of calling a 47-year-old overdue for it", () => {
    // The headline case. Asserts BEHAVIOUR, never the ceiling values — a clinical review may
    // move any maxMonths without touching this test.
    const out = atAge([], 47 * 12);
    const rv = out.filter((s) => s.vaccine.code === "rv");
    expect(rv.length).toBeGreaterThan(0);
    expect(rv.every((s) => s.status === "not_applicable")).toBe(true);
    expect(out.filter((s) => s.status !== "not_applicable").length).toBeLessThan(out.length);
  });

  it("does not mute a dose whose window is still open", () => {
    // The ceiling is a comparison, not a blanket mute: at 8 an MMR booster (no ceiling at all)
    // and a polio booster (a ceiling nowhere near) are both still overdue.
    const out = atAge([], 8 * 12);
    expect(out.some((s) => s.vaccine.code === "mmr" && s.status === "overdue")).toBe(true);
    expect(out.some((s) => s.vaccine.code === "ipv" && s.status === "overdue")).toBe(true);
    expect(
      out
        .filter((s) => ["rv", "hib", "pcv"].includes(s.vaccine.code))
        .some((s) => s.status === "overdue"),
    ).toBe(false);
  });

  it("keeps a dose that was actually given, even past its window", () => {
    // A fact outranks a catalog: a recorded rotavirus dose stays "given" at 47.
    const out = atAge([rec("rv", "1979-05-01", 1)], 47 * 12);
    const rv = out.filter((s) => s.vaccine.code === "rv");
    expect(rv[0].status).toBe("given");
    expect(rv[1].status).toBe("not_applicable");
  });

  it("credits no catalog dose for an unknown vaccine code", () => {
    const out = atAge([rec("unknown-code")], 0);
    // Nothing marked given from an unknown code — the curated catalog is not widened on a
    // guess. What the record IS counted in is `summarize(...).recorded`, below.
    expect(out.some((s) => s.status === "given")).toBe(false);
  });
});

describe("summarize", () => {
  it("counts each status independently", () => {
    const records = [rec("hepb", "2026-01-01")];
    const schedule = atAge(records, 24);
    const s = summarize(schedule, records);
    expect(s.given).toBeGreaterThanOrEqual(1);
    expect(s.due + s.overdue).toBeGreaterThan(0);
    // upcoming is not part of the summary counts.
    const given = schedule.filter((x) => x.status === "given").length;
    expect(s.given).toBe(given);
  });

  it("counts every record, including one no catalog dose could be credited for", () => {
    // "0 Recorded" sat above four recorded doses because the tile counted CREDITED
    // SCHEDULE ROWS, not records. `recorded` is what the person actually has; `given` keeps
    // meaning "catalog doses credited", which is a different and smaller number by design.
    const records = [rec("hepb", "2026-01-01", 1), rec("mmr", "2026-02-01", 1), rec("bcg")];
    const s = summarize(atAge(records, 24), records);
    expect(s.recorded).toBe(3);
    expect(s.given).toBe(2);
  });

  it("returns all-zero for an empty schedule", () => {
    expect(summarize([], [])).toEqual({ recorded: 0, given: 0, due: 0, overdue: 0 });
  });
});

describe("STATUS_LABEL", () => {
  it("has a human label for every status", () => {
    expect(STATUS_LABEL.given).toBe("Given");
    expect(STATUS_LABEL.due).toBe("Due now");
    expect(STATUS_LABEL.overdue).toBe("Overdue");
    expect(STATUS_LABEL.upcoming).toBe("Upcoming");
    expect(STATUS_LABEL.unknown).toBe("Age not recorded");
    expect(STATUS_LABEL.not_applicable).toBe("Not in the routine schedule");
  });

  it("leaves no status a screen can produce without a label", () => {
    const produced = new Set([
      ...atAge([], null).map((s) => s.status),
      ...atAge([rec("hepb", "2026-01-01", 1)], 47 * 12).map((s) => s.status),
      ...atAge([], 2).map((s) => s.status),
    ]);
    for (const status of produced) expect(STATUS_LABEL[status]).toBeTruthy();
  });
});
