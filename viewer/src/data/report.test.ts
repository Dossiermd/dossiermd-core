import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { DoseSchedule } from "@/lib/doseSchedule";
import { setUserFormatPreferences, setUserTimeZone } from "@/lib/utils";
import { FIXTURES, MAYA, THEO } from "~/test/fixtures";
import { buildReport, isScanImage, ReportSelectionError, VIEWER_REPORT_SECTIONS } from "./report";
import type { DatasetRows } from "./datasets";
import { fixtureBoot } from "~/test/archive";
import registry from "../../../tests/fixtures/measurement_registry_v1.json";
import { CLINICAL_AS_OF, clinicalArchiveRows, clinicalPolicyMetadata } from "~/test/clinical";

const report = (opts = {}) =>
  buildReport(FIXTURES, { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00", ...opts });

/** A regimen row as an archive written before `schedule` existed carries it. */
const withoutSchedule = <T extends object>(row: T): T =>
  Object.fromEntries(Object.entries(row).filter(([key]) => key !== "schedule")) as T;

it("retains original and checked lanes before thinning, with exact exclusion metadata", () => {
  const boot = fixtureBoot();
  const archive = { ...boot, manifest: { ...boot.manifest, schema_version: 4, measurement_units: registry } };
  const base = FIXTURES.measurements[0];
  const rows: DatasetRows["measurements"][] = Array.from({ length: 251 }, (_, i) => ({ ...base, id: `report-${i}`,
    metric_type: "blood_glucose" as const, measured_at: new Date(Date.UTC(2026,6,20,0,i)).toISOString(),
    value: 90.091, value2: null, unit: "mg/dL", canonical_value: 5, canonical_value2: null,
    canonical_unit: "mmol/L", canonical_status: "ready", canonical_version: 1,
  }));
  rows.push({ ...rows[0], id: "excluded", canonical_status: "unconvertible", canonical_value: null });
  const r = buildReport({ members: FIXTURES.members, measurements: rows }, { archive, memberId: MAYA, sections: ["measurements"] });
  expect(r.measurements[0]).toMatchObject({ value: 90.091, unit: "mg/dL", canonical_value: 5, canonical_unit: "mmol/L" });
  expect(r.measurement_counts).toEqual({ total: 252, included: 251, excluded: 1 });
  expect(r.measurements.length).toBeLessThan(252);
});

// A test that sets the reader's 12/24-hour preference must not leak it into the next one.
beforeEach(() => setUserTimeZone("UTC"));
afterEach(() => { localStorage.clear(); setUserTimeZone(undefined); });

describe("buildReport", () => {
  it("produces the shape ReportView renders, for one person", () => {
    const r = report();
    expect(r.member_name).toBe("Maya Rivera");
    expect(r.profile).toMatchObject({ name: "Maya Rivera", sex: "female", birth_year: 1988 });
    expect(r.window_days).toBeNull();
    // Off until ticked: it describes relatives.
    expect(r.sections).not.toContain("hereditary");
    // The section the archive genuinely cannot fill is not claimed.
    expect(r.sections).not.toContain("triggers");
    expect(r.hereditary).toEqual([]);
    expect(r.triggers).toEqual([]);
  });

  it("keeps Tier-2 records and private medications out — offline is still egress", () => {
    const r = report();
    const titles = r.records.map((x) => x.title);
    expect(titles).toContain("Asthma");
    expect(titles).not.toContain("Counselling notes");

    const names = r.supplements.map((s) => s.name);
    expect(names).toEqual(["Metformin", "Vitamin D3", "Methotrexate"]);
    expect(JSON.stringify(r)).not.toContain("Combined oral contraceptive");
  });

  it("words each item's schedule exactly as the live report does", () => {
    // `report_share.py` sends `describe_schedule(effective_schedule(s))` in `frequency` with
    // no clock formatter, and ReportView prints it as-is — so the offline copy keeps the raw
    // 24-hour times too, even for a reader who prefers a 12-hour clock.
    setUserFormatPreferences({ time_style: "h12" });
    expect(Object.fromEntries(report().supplements.map((s) => [s.name, s.frequency]))).toEqual({
      Metformin: "Every day · twice a day · with breakfast (08:00) and with dinner (18:30)",
      "Vitamin D3": "Every day · once a day",
      Methotrexate: "Wed · 20:00",
    });
  });

  it("describes a specific-days item, and a row from an archive that predates schedules", () => {
    const mwf: DoseSchedule = {
      pattern: "weekdays",
      every: 1,
      weekdays: [0, 2, 4],
      month_day: null,
      cycle_on: null,
      cycle_off: null,
      anchor_date: "2026-07-01",
      slots: [{ time: "08:00", label: null }],
      remind: true,
      tz: "Europe/London",
    };
    const [metformin, , , methotrexate] = FIXTURES.supplements;
    const supplements = [
      { ...methotrexate, frequency: "custom", schedule: mwf },
      // No `schedule`: the frequency's legacy meaning (`legacySchedule`).
      withoutSchedule(metformin),
      // …and with no start date either, the weekday comes from the export date (a Tuesday).
      {
        ...withoutSchedule(methotrexate),
        id: "0a0b0705-0000-4000-8000-000000000705",
        started_on: null,
      },
    ];
    const r = buildReport(
      { ...FIXTURES, supplements },
      { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00" },
    );
    expect(r.supplements.map((s) => s.frequency)).toEqual([
      "Mon, Wed, Fri · 08:00",
      "Every day · twice a day",
      "Tue · once a day",
    ]);
  });

  it("carries smoking and alcohol status only — never the notes", () => {
    const r = report();
    expect(r.lifestyle).toMatchObject({
      smoking_status: "former",
      cigarettes_per_day: 10,
      alcohol_units_per_week: 4,
    });
    // 2020-01-15 → 2026-07-21.
    expect(r.lifestyle?.smoke_free_days).toBe(2379);
    const serialized = JSON.stringify(r);
    expect(serialized).not.toContain("cannabis");
    expect(serialized).not.toContain("Wine with dinner");
  });

  it("carries each lab result's range source into the report", () => {
    const [panel] = FIXTURES.lab_panels.filter((p) => p.member_id === MAYA);
    const results = panel.results.map((r, i) => ({ ...r, ref_source: i === 0 ? "suggested" as const : undefined }));
    const r = buildReport({ ...FIXTURES, lab_panels: [{ ...panel, results }] }, { memberId: MAYA, sections: ["labs"] });
    expect(r.labs[0].results.map((x) => x.ref_source)).toEqual(results.map((_, i) => (i === 0 ? "suggested" : null)));
  });

  it("groups the clinical sections the way the renderer expects", () => {
    const r = report({ sections: VIEWER_REPORT_SECTIONS }); // assessments are opt-in
    expect(r.labs.map((p) => p.collected_on)).toEqual(["2026-07-02", "2026-05-06", "2026-02-06"]);
    expect(r.labs[1].results.map((x) => x.analyte)).toEqual(["total_cholesterol", "hdl", "ldl"]);
    expect(r.immunizations.map((i) => i.vaccine_code)).toEqual(["influenza"]);
    // Newest sitting first — the fixture's 2026-08-09 take (3/27, item 9 flagged) leads.
    expect(r.assessments[0]).toMatchObject({ label: "PHQ9", score: 3, max_score: 27 });
    expect(r.assessments[1]).toMatchObject({ label: "PHQ9", score: 7, max_score: 27 });
    // Metadata only, newest first: the still-being-checked referral is listed (as the server's
    // report lists it), the private letter is not.
    expect(r.documents.map((d) => d.filename)).toEqual([
      "referral-2026-07.pdf",
      "lipid-panel-2026-05.pdf",
      "knee-mri-0001.dcm",
    ]);
    // A file removed by the security check never rides a report — the server's report filters
    // `scan_status != blocked` too (report_share.py). Theo's blocked insurance card is absent.
    expect(report({ memberId: THEO }).documents.map((d) => d.filename)).toEqual(["rash-2021-02.png"]);
  });

  it("summarises the diary sections from the archive's own rows", () => {
    const r = report({ sections: VIEWER_REPORT_SECTIONS }); // the food diary is opt-in
    // Every reading OF THIS PERSON, newest first (no window was asked for).
    expect(r.measurements).toHaveLength(
      FIXTURES.measurements.filter((m) => m.member_id === MAYA).length,
    );
    expect(r.measurements[0].measured_at > r.measurements[1].measured_at).toBe(true);

    const day = r.nutrition.find((d) => d.day === "2026-07-20");
    expect(day?.entries.map((e) => e.name)).toEqual(["Porridge with berries", "Chicken salad"]);
    expect(day?.total_calories).toBe(800);

    expect(r.sleep).toMatchObject({ nights_logged: 3, avg_duration_min: 450, avg_quality: 4 });

    const [run, lift] = r.exercise;
    expect(run).toMatchObject({ performed_on: "2026-07-20", duration_seconds: 1866, duration_minutes: 31, distance_km: 5.24 });
    // A live session's start/end span wins over everything else (47 minutes).
    expect(lift).toMatchObject({ performed_on: "2026-07-18", duration_seconds: 2820, duration_minutes: 47 });
    // Only completed sets are listed, formatted like the backend's `_set_line`.
    expect(lift.exercises[0].sets).toEqual(["30 × 10", "47.5 × 6"]);
  });

  it("keeps private lab panels and cycle days out of the report", () => {
    const panels = FIXTURES.lab_panels.filter((p) => p.member_id === MAYA);
    const [hidden, ...shown] = panels;
    const lab_panels = [{ ...hidden, exclude_from_processing: true }, ...shown];
    const r = report({ sections: ["labs"] });
    const withPrivate = buildReport(
      { ...FIXTURES, lab_panels },
      { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00", sections: ["labs"] },
    );
    expect(withPrivate.labs).toHaveLength(r.labs.length - 1);
    expect(withPrivate.labs.map((p) => p.collected_on)).not.toContain(hidden.collected_on);

    const cycle_logs = FIXTURES.cycle_logs.map((c) => ({ ...c, exclude_from_processing: true }));
    const noCycle = buildReport(
      { ...FIXTURES, cycle_logs },
      { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00", sections: VIEWER_REPORT_SECTIONS },
    );
    expect(noCycle.cycle).toBeNull();
  });

  describe("a lab panel read from a document", () => {
    const panel = FIXTURES.lab_panels.find((p) => p.document_id)!;
    const doc = { ...FIXTURES.documents.find((d) => d.id === panel.document_id)!, linked_record_ids: [] as string[] };
    const record = { ...FIXTURES.records.find((r) => r.member_id === MAYA)!, id: "rec" };
    const study = { ...FIXTURES.collections[0], id: "study", linked_record_ids: [] as string[] };
    const panels = (rows: Partial<typeof FIXTURES>) => buildReport(
      { ...FIXTURES, lab_panels: [panel], documents: [doc], collections: [study], records: [record], ...rows },
      { memberId: MAYA, sections: ["labs"] }).labs.length;
    const filed = { ...doc, collection_id: study.id };

    it("is on the report while its document may leave", () => {
      expect(panels({})).toBe(1);
      expect(panels({ documents: [{ ...filed, linked_record_ids: ["rec"] }] })).toBe(1);
      expect(panels({ documents: [{ ...doc, scan_status: "not_scanned" }] })).toBe(1);
      expect(panels({ lab_panels: [{ ...panel, document_id: null }], documents: [] })).toBe(1);
    });

    it.each<[string, Partial<typeof FIXTURES>]>([
      ["is private", { documents: [{ ...doc, exclude_from_processing: true }] }],
      ["is linked to a private record", { documents: [{ ...doc, linked_record_ids: ["rec"] }], records: [{ ...record, exclude_from_processing: true }] }],
      ["is in a study linked to a private record", { documents: [filed], records: [{ ...record, exclude_from_processing: true }],
        collections: [{ ...study, linked_record_ids: ["rec"] }] }],
      ["is in a study this copy can't find", { documents: [filed], collections: [] }],
      ["is in someone else's study", { documents: [filed], collections: [{ ...study, member_id: THEO }] }],
      ["is not in this copy", { documents: [] }],
      ["is someone else's", { documents: [{ ...doc, member_id: THEO }] }],
      ["is still being checked", { documents: [{ ...doc, scan_status: "pending" }] }],
      ["was removed by the security check", { documents: [{ ...doc, scan_status: "blocked" }] }],
    ])("stays out when that document %s", (_, rows) => {
      expect(panels(rows)).toBe(0);
    });
  });

  it("computes the cycle summary with the app's own maths", () => {
    const r = report({ sections: VIEWER_REPORT_SECTIONS }); // the cycle is opt-in
    expect(r.cycle).toMatchObject({
      logged_days: 10,
      avg_cycle_length: 28,
      avg_period_length: 5,
      regularity: null, // one measured gap is not enough to call it regular
      last_period_start: "2026-07-01",
    });
    expect(r.cycle?.recent_symptoms).toContain("fatigue");
  });

  it("retains a known zero Strava moving duration instead of treating it as missing", () => {
    const r = buildReport(
      { ...FIXTURES, workouts: [{ ...FIXTURES.workouts[0], source: "strava", duration_min: 0, moving_seconds: null,
        started_at: "2026-07-20T08:00:00Z", ended_at: "2026-07-20T09:00:00Z" }] },
      { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00" },
    );
    expect(r.exercise[0].duration_minutes).toBe(0);
    expect(r.exercise[0].duration_seconds).toBe(0);
  });

  it.each([1950, 0])("retains a route-only duration of %s seconds", (moving_seconds) => {
    const r = buildReport(
      { ...FIXTURES, workouts: [{ ...FIXTURES.workouts[0], source: "manual", moving_seconds,
        duration_min: null, started_at: null, ended_at: null, exercises: [] }] },
      { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00" },
    );
    expect(r.exercise).toHaveLength(1);
    expect(r.exercise[0]).toMatchObject({ duration_seconds: moving_seconds, duration_minutes: moving_seconds === 0 ? 0 : 33 });
  });

  it.each([5200, 5200.4])("keeps exact seconds and legacy integer minutes over %s metres", (total_distance_m) => {
    const r = buildReport(
      { ...FIXTURES, workouts: [{ ...FIXTURES.workouts[0], source: "manual", moving_seconds: null,
        duration_min: 32.5, started_at: null, ended_at: null, total_distance_m, exercises: [] }] },
      { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00" },
    );
    expect(r.exercise).toHaveLength(1);
    expect(r.exercise[0]).toMatchObject({ duration_seconds: 1950, duration_minutes: 33 });
    expect(r.exercise[0].distance_km).toBeCloseTo(total_distance_m === 5200 ? 5.2 : 5.2004, 10);
  });

  it("lets route seconds win over conflicting elapsed and logged durations", () => {
    const r = buildReport(
      { ...FIXTURES, workouts: [{ ...FIXTURES.workouts[0], source: "strava", moving_seconds: 1950,
        duration_min: 40, started_at: "2026-07-20T08:00:00Z", ended_at: "2026-07-20T09:00:00Z" }] },
      { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00" },
    );
    expect(r.exercise[0]).toMatchObject({ duration_seconds: 1950, duration_minutes: 33 });
  });

  it("sums completed finite duration sets and omits invalid historical set lines", () => {
    const base = FIXTURES.workouts[0];
    const exercise = base.exercises![0];
    const template = exercise.sets![0];
    const r = buildReport(
      { ...FIXTURES, workouts: [{ ...base, duration_min: null, moving_seconds: null,
        started_at: null, ended_at: null, total_distance_m: 9999,
        exercises: [{ ...exercise, sets: [1900, 50, NaN, Infinity, -10].map((duration_seconds, i) => ({
          ...template, weight: null, reps: null, duration_seconds, distance_m: i < 2 ? 2600 : null,
        })).concat([{ ...template, weight: null, reps: null, duration_seconds: 900, distance_m: 1000, completed: false }]) }],
      }] },
      { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00" },
    );
    expect(r.exercise[0]).toMatchObject({ duration_seconds: 1950, duration_minutes: 33, distance_km: 5.2 });
    expect(r.exercise[0].exercises[0].sets).toEqual(["2.60 km · 31:40", "2.60 km · 0:50"]);
  });

  it("omits invalid historical duration sources instead of emitting a known zero", () => {
    const r = buildReport(
      { ...FIXTURES, workouts: [{ ...FIXTURES.workouts[0], source: "strava", moving_seconds: Infinity,
        duration_min: NaN, started_at: "not-a-date", ended_at: null, exercises: [] }] },
      { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00" },
    );
    expect(r.exercise[0]).toMatchObject({ duration_seconds: null, duration_minutes: null });
  });

  it.each(["manual", "strava"])("omits a missing duration for a %s workout", (source) => {
    const r = buildReport(
      {
        ...FIXTURES,
        workouts: [{ ...FIXTURES.workouts[0], source, duration_min: null,
          started_at: null, ended_at: null, moving_seconds: null, exercises: [] }],
      },
      { memberId: MAYA, generatedAt: "2026-07-21T09:15:00+00:00" },
    );
    expect(r.exercise[0].duration_minutes).toBeNull();
    expect(r.exercise[0].duration_seconds).toBeNull();
  });

  it("bounds the diary sections when a window is asked for", () => {
    const r = report({ windowDays: 7, sections: VIEWER_REPORT_SECTIONS });
    expect(r.window_days).toBe(7);
    expect(r.nutrition).toHaveLength(1);
    expect(r.measurements.every((m) => m.measured_at >= "2026-07-14")).toBe(true);
    // Records and labs are a person's history — a window never hides them.
    expect(r.records.length).toBeGreaterThan(0);
  });

  it("carries a record's date precision so the report never turns a year into a day", () => {
    const r = report();
    const year = r.records.find((rec) => rec.title === "Approximate-year allergy");
    expect(year).toMatchObject({ date_precision: "year", occurred_year: 2015, occurred_on: null, occurred_on_approximate: true });
    // An older archive row without the field stays absent-precision (read as day by the helpers).
    expect(r.records.find((rec) => rec.title === "Asthma")?.date_precision).toBeNull();
  });

  it("honours an explicit section list", () => {
    const r = report({ sections: ["profile", "labs"] });
    expect(r.sections).toEqual(["profile", "labs"]);
    expect(r.records).toEqual([]);
    expect(r.supplements).toEqual([]);
    expect(r.labs).toHaveLength(3);
  });

  it("never holds another person's rows, nor a row that names nobody", () => {
    const nobody = { ...FIXTURES.records[0], id: "nobody", title: "Unfiled", member_id: null as unknown as string };
    const theo = { ...FIXTURES, records: [...FIXTURES.records, nobody], social_histories: FIXTURES.social_histories };
    // Hereditary risk is about relatives, by design (`hereditaryRisk` in tree.test.ts).
    const sections = VIEWER_REPORT_SECTIONS.filter((key) => key !== "hereditary");
    const r = buildReport(theo, { memberId: THEO, sections, generatedAt: "2026-07-21T09:15:00+00:00" });
    expect(r.member_name).toBe("Theo Rivera");
    expect(r.records.map((x) => x.title)).toEqual(["Eczema"]);
    expect(r.lifestyle).toBeNull();
    expect(r.cycle).toBeNull();
    expect(JSON.stringify(r)).not.toMatch(/Unfiled|Asthma|Metformin|Porridge/);
  });

  it("is empty, not broken, for a person with nothing recorded", () => {
    const r = buildReport({ members: FIXTURES.members }, { memberId: THEO });
    expect(r.records).toEqual([]);
    expect(r.sleep).toBeNull();
    expect(r.cycle).toBeNull();
    expect(r.lifestyle).toBeNull();
  });
});


describe("measurement account-day report windows", () => {
  it.each([
    ["Europe/London", "2026-03-29T00:00:00Z", "2026-03-29T23:00:00Z"],
    ["Europe/London", "2026-10-24T23:00:00Z", "2026-10-26T00:00:00Z"],
    ["Asia/Kathmandu", "2026-10-15T18:15:00Z", "2026-10-16T18:15:00Z"],
  ])("canonical_window_preserves_mixed_units_and_fractional_final_second in %s from %s", (zone, start, end) => {
    setUserTimeZone(zone);
    const boot = fixtureBoot();
    const archive = { ...boot, manifest: { ...boot.manifest, schema_version: 4, measurement_units: registry } };
    const inside = [start,
      ...(start === "2026-10-24T23:00:00Z" ? ["2026-10-25T01:30:00+01:00", "2026-10-25T01:30:00+00:00"] : []),
      new Date(Date.parse(end) - 1).toISOString()];
    const measurements = [new Date(Date.parse(start) - 1).toISOString(), ...inside, end].map((at, i, all) => {
      const canonical = i === 0 || i === all.length - 1 ? 25 : 5;
      const mg = i % 2 === 1;
      return { ...FIXTURES.measurements[0], id: `window-${i}`, metric_type: "blood_glucose" as const,
        measured_at: at, value: mg ? (canonical === 5 ? 90.091 : 450.455) : canonical, value2: null,
        unit: mg ? "mg/dL" : "mmol/L", canonical_value: canonical, canonical_value2: null,
        canonical_unit: "mmol/L", canonical_status: "ready" as const, canonical_version: 1 };
    });
    // Two account dates at the following midnight resolve exactly to the selected day.
    const r = buildReport({ members: FIXTURES.members, measurements }, {
      archive, memberId: MAYA, sections: ["measurements"], generatedAt: end, windowDays: 2,
    });
    expect(r.measurements.map(m => Date.parse(m.measured_at)).sort()).toEqual(inside.map(Date.parse).sort());
    expect(r.measurements.map(m => m.canonical_value)).toEqual(inside.map(() => 5));
    expect(r.measurements.find(m => m.measured_at === start)).toMatchObject({ value: 90.091, unit: "mg/dL" });
    expect(r.measurement_counts).toEqual({ total: inside.length, included: inside.length, excluded: 0 });
    expect(r.measurement_window).toEqual({
      start: new Date(start).toISOString(), end_exclusive: new Date(end).toISOString(), tz: zone, assumed_utc: false,
    });
  });

  it.each([
    ["Europe/London", "2026-03-29T00:00:00Z", "2026-03-29T12:00:00Z"],
    ["Europe/London", "2026-10-24T23:00:00Z", "2026-10-25T12:00:00Z"],
    ["Asia/Kathmandu", "2026-10-15T18:15:00Z", "2026-10-16T12:00:00Z"],
    ["Pacific/Kiritimati", "2026-10-15T10:00:00Z", "2026-10-16T09:00:00Z"],
  ])("includes the export's account day in %s and caps it at the export instant", (zone, start, asOf) => {
    setUserTimeZone(zone);
    const measurement = FIXTURES.measurements[0];
    const measurements = [
      { ...measurement, measured_at: new Date(Date.parse(start) - 1).toISOString(), value: 99 },
      { ...measurement, measured_at: start, value: 80 },
      { ...measurement, measured_at: new Date(Date.parse(asOf) - 1).toISOString(), value: 81 },
      { ...measurement, measured_at: asOf, value: 100 },
      { ...measurement, measured_at: "2030-01-01T00:00:00Z", value: 101 },
    ];
    const r = buildReport({ ...FIXTURES, measurements }, { memberId: MAYA, sections: ["measurements"], generatedAt: asOf, windowDays: 1 });
    expect(r.measurements.map(m => m.value)).toEqual([81, 80]);
    expect(r).toHaveProperty("measurement_window", { start: new Date(start).toISOString(), end_exclusive: new Date(asOf).toISOString(), tz: zone, assumed_utc: false });
  });

  it("counts seven Auckland account dates while leaving date-keyed diaries on their existing policy", () => {
    setUserTimeZone("Pacific/Auckland");
    const asOf = "2026-10-16T10:00:00Z";
    const base = FIXTURES.measurements[0];
    const measurements = [
      { ...base, measured_at: "2026-10-09T10:59:59.999999Z", value: 99 },
      { ...base, measured_at: "2026-10-09T11:00:00Z", value: 80 },
      { ...base, measured_at: "2026-10-16T09:59:59.999999Z", value: 81 },
      { ...base, measured_at: asOf, value: 100 },
    ];
    const food_entries = [9, 10].map(day => ({ ...FIXTURES.food_entries[0], id: `food-${day}`, logged_on: `2026-10-${String(day).padStart(2, "0")}` }));
    // The food diary is opt-in, so it is selected explicitly here.
    const r = buildReport({ ...FIXTURES, measurements, food_entries }, { memberId: MAYA, sections: ["measurements", "nutrition"], generatedAt: asOf, windowDays: 7 });
    expect(r.measurements.map(m => m.value)).toEqual([81, 80]);
    expect(r.nutrition.map(day => day.day)).toEqual(["2026-10-10", "2026-10-09"]);
    expect(r).toHaveProperty("measurement_window", { start: "2026-10-09T11:00:00.000Z", end_exclusive: "2026-10-16T10:00:00.000Z", tz: "Pacific/Auckland", assumed_utc: false });
  });

  it.each(["2026-10-16T10:00:00.123456Z", "2026-10-16T15:45:00.123456+05:45"])("preserves microsecond membership and the exact export cap %s", (asOf) => {
    setUserTimeZone("Asia/Kathmandu");
    const measurements = [
      { ...FIXTURES.measurements[0], measured_at: "2026-10-16T10:00:00.123455Z", value: 80 },
      { ...FIXTURES.measurements[0], measured_at: "2026-10-16T15:45:00.123455+05:45", value: 81 },
      { ...FIXTURES.measurements[0], measured_at: "2026-10-16T10:00:00.123456Z", value: 99 },
      { ...FIXTURES.measurements[0], measured_at: "2026-10-16T10:00:00.123457Z", value: 100 },
    ];
    const r = buildReport({ ...FIXTURES, measurements }, { memberId: MAYA, sections: ["measurements"], generatedAt: asOf, windowDays: 1 });
    expect(r.measurements.map(m => m.value).sort()).toEqual([80, 81]);
    expect(r.measurement_window?.start).toBe("2026-10-15T18:15:00.000Z");
    expect(r.measurement_window?.end_exclusive).toBe(asOf);
  });

  it("keeps all history when windowDays is omitted", () => {
    setUserTimeZone("Asia/Kathmandu");
    const measurements = ["2000-01-01T00:00:00Z", "2030-01-01T00:00:00Z"].map(measured_at => ({ ...FIXTURES.measurements[0], measured_at }));
    const r = buildReport({ ...FIXTURES, measurements }, { memberId: MAYA, generatedAt: "2026-10-16T12:00:00Z" });
    expect(r.measurements).toHaveLength(2);
    expect(r).toHaveProperty("measurement_window", { start: null, end_exclusive: null, tz: "Asia/Kathmandu", assumed_utc: false });
  });
});

it("normalizes unqualified archive sleep totals before report reduction",()=>{
 const rows=FIXTURES.sleep_entries.map(e=>({...e,duration_basis:undefined}));
 const r=buildReport({...FIXTURES,sleep_entries:rows},{memberId:MAYA,generatedAt:"2026-07-21T09:15:00+00:00"});
 expect(r.sleep?.avg_duration_min).toBeNull();
 expect(r.sleep?.nights?.every(n=>n.duration_min==null)).toBe(true);
 expect(rows[0].duration_min).toBe(460);
});

it("reports old archive totals conservatively and keeps the in-bed average", () => {
  const old = { ...FIXTURES.sleep_entries[0], duration_min: 480,
    sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z" };
  const { duration_basis: _basis, in_bed_min: _inBed, ...legacy } = old;
  const r = buildReport({ ...FIXTURES, sleep_entries: [legacy] }, {
    memberId: MAYA, generatedAt: "2026-07-21T09:15:00Z",
  });
  expect(r.sleep).toMatchObject({ nights_logged: 1, eligible_nights: 0,
    avg_duration_min: null, avg_in_bed_min: 480, in_bed_nights: 1 });
  expect(r.sleep!.nights![0]).toMatchObject({ duration_min: null, duration_basis: "unknown", legacy_duration_min: 480, in_bed_min: 480 });
});

it("summarizes every eligible night before bounding the report table", () => {
  const rows = Array.from({ length: 65 }, (_, i) => ({ ...FIXTURES.sleep_entries[0],
    id: `night-${i}`, night_of: new Date(Date.UTC(2026, 6, 21-i)).toISOString().slice(0,10),
    sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z",
    duration_min: i === 0 ? 600 : i === 63 ? 420 : i === 64 ? 390 : 480,
    duration_basis: i === 0 || i === 64 ? "device" as const : i === 63 ? "reported" as const : undefined,
  }));
  const r = buildReport({ ...FIXTURES, sleep_entries: rows }, { memberId: MAYA, generatedAt: "2026-07-21T09:15:00Z" });
  expect(r.sleep).toMatchObject({ nights_logged: 65, eligible_nights: 2, avg_duration_min: 405, avg_in_bed_min: 480, in_bed_nights: 65 });
  expect(r.sleep!.nights).toHaveLength(60);
  expect(r.sleep!.nights![0]).toMatchObject({ duration_min: 600, duration_basis: "device", in_bed_min: 480 });
  expect(r.records.map(row => row.title)).not.toContain("Counselling notes");
  expect(JSON.stringify(r)).not.toContain("Combined oral contraceptive");
});

it.each([
  ["2025-03-30", "2025-03-29T23:00:00+00:00", "2025-03-30T07:00:00+01:00", 420],
  ["2025-10-26", "2025-10-25T23:00:00+01:00", "2025-10-26T07:00:00+00:00", 540],
  ["2025-07-02", "2025-07-01T23:00:00+05:45", "2025-07-02T07:00:00+05:45", 480],
])("renders the server/archive interval vector %s with an explicit window", (night_of, sleep_start, sleep_end, span) => {
  const row = { ...FIXTURES.sleep_entries[0], night_of: String(night_of), sleep_start: String(sleep_start), sleep_end: String(sleep_end), duration_min: null, duration_basis: "unknown" as const };
  const r = buildReport({ ...FIXTURES, sleep_entries: [row] }, { memberId: MAYA, generatedAt: "2025-10-27T09:15:00Z", windowDays: 365 });
  expect(r.sleep).toMatchObject({ avg_duration_min: null, eligible_nights: 0, avg_in_bed_min: span, in_bed_nights: 1 });
});

it("counts and averages one person's nights when two people slept on the same date", () => {
  const row = { ...FIXTURES.sleep_entries[0], night_of: "2026-07-20", duration_basis: "reported" as const,
    sleep_start: "2026-07-19T23:00:00Z", sleep_end: "2026-07-20T07:00:00Z", duration_min: 420 };
  const rows = { ...FIXTURES, sleep_entries: [row, { ...row, id: "theo-night", member_id: THEO, duration_min: 390 }] };
  for (const [memberId, avg_duration_min] of [[MAYA, 420], [THEO, 390]] as const) {
    expect(buildReport(rows, { memberId, generatedAt: "2026-07-21T09:15:00Z" }).sleep)
      .toMatchObject({ nights_logged: 1, eligible_nights: 1, in_bed_nights: 1, avg_duration_min });
  }
});

it("rounds sleep averages half away from zero, like the live report", () => {
  // Same vector as tests/test_report_builder.py (rounds_half_away_from_zero_like_the_offline_report):
  // asleep mean 450.5, in-bed mean 480.5, quality mean 3.25 (Python's round gave 450/480/3.2).
  const vectors: ["device" | undefined, number, number, number][] = [
    ["device", 450, 0, 3], ["device", 451, 1, 3], [undefined, 480, 0, 3], [undefined, 481, 1, 4],
  ];
  const rows = vectors.map(([duration_basis, duration_min, extra, quality], i) => {
    const day = new Date(Date.UTC(2026, 6, 20 - i)).toISOString().slice(0, 10);
    return { ...FIXTURES.sleep_entries[0], id: `round-${i}`, night_of: day, quality, duration_min,
      duration_basis, sleep_start: `${day}T00:00:00Z`, sleep_end: `${day}T08:0${extra}:00Z` };
  });
  const r = buildReport({ ...FIXTURES, sleep_entries: rows }, { memberId: MAYA, generatedAt: "2026-07-21T09:15:00Z" });
  expect(r.sleep).toMatchObject({ avg_duration_min: 451, avg_in_bed_min: 481, avg_quality: 3.3,
    eligible_nights: 2, in_bed_nights: 4 });
});

// The report's summaries reduce the FULL selected rows (before thinning) against
// the archive's REPORT-scope policy — never the owner's, never a local resolution.
describe("report-scoped measurement summaries", () => {
  const archiveWith = (meta: object | null) => {
    const boot = fixtureBoot();
    return { ...boot, ...(meta ?? {}), manifest: { ...boot.manifest, schema_version: 6, measurement_units: registry, ...(meta ?? {}) } };
  };

  it("reduces the five originals with the exported report policy", () => {
    const r = buildReport({ members: FIXTURES.members, measurements: clinicalArchiveRows(MAYA) }, {
      archive: archiveWith(clinicalPolicyMetadata(MAYA)), memberId: MAYA, sections: ["measurements"], generatedAt: CLINICAL_AS_OF,
    });
    expect(r.measurement_summaries).toHaveLength(1);
    const s = r.measurement_summaries![0];
    expect(s.mean).toBeCloseTo(7.58, 12);
    expect(s.percentages?.within).toBe(75);
    expect(s.counts?.within).toBe(4);
    expect(s.resolved_range?.label).toBe("Shared target");
    expect(s.complete).toBe(true);
  });

  it("has no summary without an exported policy, or for an incomplete dataset", () => {
    const rows = { members: FIXTURES.members, measurements: clinicalArchiveRows(MAYA) };
    const opts = { memberId: MAYA, sections: ["measurements"], generatedAt: CLINICAL_AS_OF };
    expect(buildReport(rows, { ...opts, archive: archiveWith(null) }).measurement_summaries).toEqual([]);
    expect(buildReport(rows, { ...opts, archive: archiveWith(clinicalPolicyMetadata(MAYA)), measurementsComplete: false })
      .measurement_summaries).toEqual([]);
  });

  it("never stages a child's blood pressure as an adult's", () => {
    const glucose = clinicalPolicyMetadata(MAYA).resolved_measurement_ranges;
    const bp = [120, 126, 132, 138, 144].map((value, i) => ({ ...clinicalArchiveRows(MAYA)[i], metric_type: "blood_pressure" as const,
      unit: "mmHg", value, value2: 84, canonical_value: value, canonical_value2: 84, canonical_unit: "mmHg" }));
    const report = glucose.report.map((s) => ({ ...s, metric_type: "blood_pressure" as const, unit: "mmHg", policy: { ...s.policy,
      consensus_bands: {}, resolved_range: { ...s.policy.resolved_range, unit: "mmHg" } } }));
    const maya = FIXTURES.members.find((m) => m.id === MAYA)!;
    const share = (birth_year: number) => buildReport({ members: [{ ...maya, birth_date: null, birth_year }], measurements: bp }, {
      archive: archiveWith({ ...clinicalPolicyMetadata(MAYA), resolved_measurement_ranges: { ...glucose, report } }),
      memberId: MAYA, sections: ["measurements"], generatedAt: CLINICAL_AS_OF,
    }).measurement_summaries!.map((s) => s.bp_below_stage1);
    expect(share(1986)).toEqual([{ numerator: 0, denominator: 5, percentage: 0 }]);
    expect(share(2018)).toEqual([null]);
  });

  it("summarises the same series separately for two people", () => {
    const meta = clinicalPolicyMetadata(MAYA);
    const theo = clinicalPolicyMetadata(THEO).resolved_measurement_ranges;
    const both = { ...meta, resolved_measurement_ranges: { ...meta.resolved_measurement_ranges,
      app: [...meta.resolved_measurement_ranges.app, ...theo.app], report: [...meta.resolved_measurement_ranges.report, ...theo.report] } };
    const measurements = [...clinicalArchiveRows(MAYA), ...clinicalArchiveRows(THEO).slice(1).map((m) => ({ ...m, id: `t-${m.id}` }))];
    for (const [memberId, count] of [[MAYA, clinicalArchiveRows(MAYA).length], [THEO, clinicalArchiveRows(THEO).length - 1]] as const) {
      const r = buildReport({ members: FIXTURES.members, measurements }, {
        archive: archiveWith(both), memberId, sections: ["measurements"], generatedAt: CLINICAL_AS_OF,
      });
      expect(r.measurement_summaries!.map((x) => [x.member_id, x.n_total])).toEqual([[memberId, count]]);
      expect(r.measurements).toHaveLength(count);
    }
  });
});

it("lists a scan study once, not once per slice", () => {
  const slice = FIXTURES.documents.find((d) => d.collection_id)!;
  const study = FIXTURES.collections[0];
  const r = buildReport({ ...FIXTURES, documents: [slice, { ...slice, id: "slice-2", filename: "knee-mri-0002.dcm" }] },
    { memberId: MAYA, sections: ["documents"] });
  expect(r.documents).toEqual([{
    filename: slice.filename, display_name: `${study.name} (2 files)`, document_type: study.document_type,
    document_date: study.collection_date, size_bytes: 2 * slice.size_bytes,
  }]);
});

// The same vectors as tests/test_report_condition.py.
it.each([
  ["application/dicom", "a.dcm", true],
  ["image/png", "a.png", true],
  ["application/octet-stream", "IM0001", true],
  ["application/octet-stream", "1.2.840.113", true],
  ["application/octet-stream", "IM0001.MR", true],
  ["application/octet-stream", "CT.0001.IMA", true],
  ["application/octet-stream", "slice001.img", true],
  ["application/octet-stream", "a.dcm", true],
  ["application/octet-stream", "report.doc", false],
  ["application/octet-stream", "report.html", false],
  ["application/octet-stream", "loop.mp4", false],
  ["application/pdf", "IM0001", false],
] as const)("knows a scan image: %s %s", (type, name, scan) => {
  expect(isScanImage(type, name)).toBe(scan);
});

describe("a study or link that touches something private", () => {
  const slice = { ...FIXTURES.documents.find((d) => d.collection_id)!, linked_record_ids: [] };
  const study = { ...FIXTURES.collections[0], linked_record_ids: [] };
  const two = { ...slice, id: "slice-2", filename: "knee-mri-0002.dcm" };
  const listed = (rows: Partial<typeof FIXTURES>) => buildReport({ ...FIXTURES, ...rows },
    { memberId: MAYA, sections: ["documents"] }).documents.map((d) => d.display_name || d.filename);

  it("lists the open slices by file, never by the study's name, when one slice is private", () => {
    expect(listed({ documents: [slice, { ...two, exclude_from_processing: true }], collections: [study] }))
      .toEqual([slice.display_name || slice.filename]);
  });

  it("does the same when the export left a private slice out", () => {
    expect(listed({ documents: [slice], collections: [{ ...study, files_left_out: true }] }))
      .toEqual([slice.display_name || slice.filename]);
  });

  it("lists a written report filed with the scan on its own line, whatever its type says", () => {
    expect(listed({ documents: [slice, { ...two, filename: "radiology.pdf", content_type: "application/pdf" }], collections: [study] }).sort())
      .toEqual([study.name, "radiology.pdf"].sort());
    expect(listed({ documents: [slice, { ...two, display_name: "Radiologist's letter", document_type: "letter" }], collections: [study] }).sort())
      .toEqual([study.name, "Radiologist's letter"].sort());
  });

  it("counts a slice whose name has no known extension as part of the scan", () => {
    expect(listed({ documents: [slice, { ...two, filename: "IM0002", content_type: "application/octet-stream" }], collections: [study] }))
      .toEqual([`${study.name} (2 files)`]);
  });

  it("keeps the name and date the person gave one image", () => {
    const named = { ...two, display_name: "Best view", document_date: "2025-02-03" };
    const r = buildReport({ ...FIXTURES, documents: [slice, named], collections: [study] }, { memberId: MAYA, sections: ["documents"] });
    expect(r.documents.map((d) => [d.display_name, d.document_date]))
      .toEqual([[study.name, slice.document_date], ["Best view", "2025-02-03"]]);
  });

  it("gives images dated differently a line of their own, so no line shows a wrong date", () => {
    const later = { ...two, document_date: "2027-02-03" };
    const r = buildReport({ ...FIXTURES, documents: [slice, { ...slice, id: "slice-3" }, later], collections: [study] },
      { memberId: MAYA, sections: ["documents"] });
    expect(r.documents.map((d) => [d.display_name, d.document_date, d.size_bytes])).toEqual([
      [study.name, "2027-02-03", later.size_bytes], [`${study.name} (2 files)`, slice.document_date, 2 * slice.size_bytes],
    ]);
  });

  it("keeps the files of an ordinary folder apart", () => {
    expect(listed({ documents: [slice, two], collections: [{ ...study, document_type: "letter" }] })).toHaveLength(2);
  });

  it("leaves out a file linked to a private or unknown record, directly or through its study", () => {
    const record = FIXTURES.records.find((r) => r.member_id === MAYA)!;
    const open = { ...record, id: "open", exclude_from_processing: false };
    const secret = { ...record, id: "secret", exclude_from_processing: true };
    const linked = (id: string) => ({ records: [open, secret], collections: [study], documents: [{ ...slice, linked_record_ids: [id] }] });
    expect(listed(linked("open"))).toEqual([study.name]);
    expect(listed(linked("secret"))).toEqual([]);
    expect(listed(linked("gone"))).toEqual([]);
    expect(listed({ documents: [slice], collections: [] })).toEqual([]);
    expect(listed({ records: [open, secret], documents: [slice], collections: [{ ...study, linked_record_ids: ["secret"] }] })).toEqual([]);
  });
});

describe("whether a BMI may be read against the adult bands", () => {
  const maya = FIXTURES.members.find((m) => m.id === MAYA)!;
  const bmi = { ...FIXTURES.measurements[0], member_id: MAYA, metric_type: "bmi" as const, unit: "kg/m²", value: 16, value2: null };
  const adult = (member: Partial<typeof maya> & { birth_date?: string | null }, generatedAt = "2026-07-01T10:00:00Z",
    measurements: DatasetRows["measurements"][] = [bmi]) =>
    buildReport({ members: [{ ...maya, ...member }], measurements }, { memberId: MAYA, sections: ["measurements"], generatedAt }).adult_bmi_bands;

  // The same vectors as tests/test_report_builder.py.
  it.each<[string, Parameters<typeof adult>[0], boolean]>([
    ["18 today", { birth_date: "2008-07-01", birth_year: 2008 }, true],
    ["18 tomorrow", { birth_date: "2008-07-02", birth_year: 2008 }, false],
    ["a child by year alone", { birth_date: null, birth_year: 2009 }, false],
    ["18 this year by year alone", { birth_date: null, birth_year: 2008 }, true],
    ["a corrected year beside a stale date", { birth_date: "1988-07-02", birth_year: 2016 }, false],
    ["of unknown age", { birth_date: null, birth_year: null }, true],
    ["who died as a child", { birth_date: "1980-01-01", birth_year: 1980, is_deceased: true, deceased_on: "1990-01-01" }, false],
    ["who died as a child, on an unknown day", { birth_date: "2016-01-01", birth_year: 2016, is_deceased: true, deceased_on: null }, false],
  ])("for someone %s", (_, member, expected) => {
    expect(adult(member)).toBe(expected);
  });

  it("goes by the export date in the account's zone, not the day the archive is opened", () => {
    expect(adult({ birth_date: "2000-06-01", birth_year: 2000 }, "2016-07-01T10:00:00Z")).toBe(false);
    const eighteenOnTheSecond = { birth_date: "2008-07-02", birth_year: 2008 };
    expect(adult(eighteenOnTheSecond, "2026-07-01T22:30:00Z")).toBe(false);
    setUserTimeZone("Pacific/Auckland"); // 22:30 UTC on 1 July is already the 2nd there
    expect(adult(eighteenOnTheSecond, "2026-07-01T22:30:00Z")).toBe(true);
  });

  it("gives the profile the age from the full birth date, not the birth year's estimate", () => {
    const age = (sections: string[]) => buildReport({ members: [{ ...maya, birth_date: "1986-11-20", birth_year: 1986 }] },
      { memberId: MAYA, sections, generatedAt: "2026-07-01T10:00:00Z" }).profile?.age_years;
    expect(age(["profile"])).toBe(39);
    expect(age(["records"])).toBeUndefined();
  });

  it("says nothing about the person's age when there is no BMI reading", () => {
    expect(adult({ birth_date: "2016-01-01", birth_year: 2016 }, undefined, [FIXTURES.measurements[0]])).toBe(true);
  });
});

describe("section policy offline", () => {
  // Independently literal (not read from the shared fixture).
  const SAFE = ["profile", "records", "measurements", "labs", "supplements", "treatments", "lifestyle", "exercise", "sleep", "documents"];

  it("defaults to the safe sections, never a sensitive one", () => {
    const r = report();
    expect(r.sections).toEqual(SAFE);
    expect(r.nutrition).toEqual([]);
    expect(r.cycle).toBeNull();
    expect(r.assessments).toEqual([]);
  });

  it("refuses an explicit empty selection and leaves the archive rows intact", () => {
    const before = JSON.stringify(FIXTURES);
    let refused: unknown = null;
    try {
      report({ sections: [] });
    } catch (error) {
      refused = error;
    }
    expect(refused).toBeInstanceOf(ReportSelectionError);
    expect((refused as ReportSelectionError).code).toBe("report_sections_empty");
    expect(JSON.stringify(FIXTURES)).toBe(before);
  });

  it("still builds an explicitly selected sensitive section", () => {
    const r = report({ sections: ["nutrition"] });
    expect(r.sections).toEqual(["nutrition"]);
    expect(r.nutrition.length).toBeGreaterThan(0);
  });
});

// The offline report carries the live report's food-only metadata
// shape against the archive's own frozen reference, for ONE person, with an unknown population.
describe("offline report nutrient reference", () => {
  it("attaches one person's unrounded food day totals against the archived rows", () => {
    const r = report({ archive: fixtureBoot(), sections: ["nutrition"] });
    const day = r.nutrition.find((d) => d.day === "2026-07-20")!;
    const meta = day.nutrient_interpretation!;
    expect(meta.basis).toBe("food_only");
    expect(meta.reference_version).toBe("nih-fnb-adult-ul-2026-10-16-v1");
    expect(meta.days).toEqual([expect.objectContaining({ day: "2026-07-20", nutrients: { iron_mg: 2.4 } })]);
    expect(meta.days![0].assessments!.iron_mg!.reason).toBe("person_unknown");
  });

  it("never assesses without the archive's reference", () => {
    const boot = fixtureBoot();
    const noReference = report({ archive: { ...boot, manifest: { ...boot.manifest, nutrient_reference: undefined } }, sections: ["nutrition"] });
    expect(noReference.nutrition.every((d) => d.nutrient_interpretation == null)).toBe(true);
  });
});
