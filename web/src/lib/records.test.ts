import { afterEach, describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/record_dates_v1.json";
import {
  codingAfterTitleEdit,
  emptyRecordFormValue,
  isCodeableRecordType,
  parseRecordYear,
  RECORD_COPY,
  recordCreateBody,
  recordDateError,
  recordDateGroup,
  recordDateLabel,
  recordDateRangeLabel,
  recordFormValue,
  recordStatus,
  recordUpdateBody,
  recordVocabulary,
  type RecordCodingState,
  type RecordFormValue,
  recordFormSavable,
} from "./records";
import type { MedicalRecord } from "./types";
import { formatDate, setUserFormatPreferences } from "./utils";

// Shared vectors with Android RecordDatePrecisionTest.kt ↔ iOS RecordDatePrecisionTests.swift.

const existing: MedicalRecord = {
  id: "r1", member_id: "m1", record_type: "condition", date_precision: "day",
  occurred_on: "2020-04-03", occurred_year: null, occurred_on_approximate: false, ended_on: null,
  title: "Type 2 diabetes", body: null, exclude_from_processing: false, is_hereditary: false,
  inheritance_pattern: null, code_system: "icd10", code: "E11", code_display: "Type 2 diabetes", details: null,
};

const form = (overrides: Partial<RecordFormValue>): RecordFormValue => ({
  ...emptyRecordFormValue("condition"), ...overrides,
});

afterEach(() => setUserFormatPreferences({}));

describe("record dates (fixture)", () => {
  it.each(fixture.labels)("labels %j", ({ record, label }) => {
    expect(recordDateLabel(record)).toBe(label);
  });

  it.each(fixture.day_labels)("labels day %j through the account format", ({ record, day, approximate }) => {
    expect(recordDateLabel(record)).toBe(`${approximate ? "~" : ""}${formatDate(day)}`);
  });

  it("follows the account date format, whatever the device zone", () => {
    setUserFormatPreferences({ country: "GB", date_style: null, time_style: null, timezone: "Asia/Kathmandu" });
    expect(recordDateLabel({ occurred_on: "2020-03-29" })).toBe(formatDate("2020-03-29"));
    expect(recordDateLabel({ occurred_on: "2020-03-29" })).toContain("29");
    expect(recordDateLabel({ date_precision: "year", occurred_year: 2020 })).toBe("2020");
  });

  it.each(fixture.ranges)("ranges %j", ({ record, start, end }) => {
    expect(recordDateRangeLabel(record)).toBe(end ? `${start} – ${formatDate(end)}` : start);
  });

  it.each(fixture.groups)("groups %j", ({ record, group }) => {
    expect(recordDateGroup(record)).toEqual(group);
  });

  it("keeps years and unknown dates honest", () => {
    expect(recordDateLabel({ date_precision: "year", occurred_year: 2015 })).toBe("2015");
    expect(recordDateLabel({ date_precision: "year", occurred_year: 2015, occurred_on_approximate: true })).toBe("Around 2015");
    expect(recordDateLabel({ occurred_on: null })).toBe("Date unknown");
    expect(recordDateGroup({ date_precision: "year", occurred_year: 2015 })).toEqual({ kind: "year", year: 2015 });
    expect(recordStatus({ record_type: "note" })).toBe("Note");
    expect(recordStatus({ record_type: "procedure", details: { outcome: "Successful" } })).toBe("Successful");
  });
});

describe("typed years (fixture)", () => {
  it.each(fixture.years)("parses $text strictly", ({ text, year }) => {
    expect(parseRecordYear(text)).toBe(year);
  });
  it("offers the catalogue for conditions, allergies and intolerances only", () => {
    expect(["condition", "allergy", "intolerance", "family_history", "procedure"].map(isCodeableRecordType))
      .toEqual([true, true, true, false, false]);
  });
});

describe("record vocabulary and status (fixture)", () => {
  it.each(Object.entries(fixture.vocabulary))("%s", (type, vocabulary) => {
    expect(recordVocabulary(type)).toEqual(vocabulary);
  });

  it.each(fixture.statuses.cases)("status %j", ({ record, status }) => {
    expect(recordStatus(record, fixture.statuses.today)).toBe(status);
  });

  it("never calls a note or procedure Active", () => {
    for (const type of ["note", "procedure"]) expect(recordStatus({ record_type: type })).not.toBe("Active");
  });
});

describe("coding decisions (fixture)", () => {
  it.each(fixture.coding_after_title_edit)("%j", ({ state, has_code, original, edited, next }) => {
    expect(codingAfterTitleEdit(state as RecordCodingState, has_code, original, edited)).toBe(next);
  });
});

describe("editor bodies (fixture)", () => {
  it.each(fixture.update_bodies)("$name update body", ({ form: input, dates, coding }) => {
    const value = form({ ...input, precision: input.precision as RecordFormValue["precision"],
      coding: input.coding as RecordCodingState });
    const body = JSON.parse(JSON.stringify(recordUpdateBody(value, existing)));
    for (const [key, expected] of Object.entries(dates)) expect(body[key]).toEqual(expected);
    for (const key of Object.keys(dates)) expect(Object.prototype.hasOwnProperty.call(body, key)).toBe(true);
    if (coding) expect(body).toMatchObject(coding);
    else for (const key of ["code_system", "code", "code_display"]) expect(body).not.toHaveProperty(key);
  });

  it("sends the same dates on create", () => {
    for (const { form: input, dates } of fixture.update_bodies) {
      const body = recordCreateBody(form({ ...input, precision: input.precision as RecordFormValue["precision"],
        coding: "preserve" }), "m1");
      expect(body).toMatchObject({ member_id: "m1", ...dates });
    }
  });

  it("replaces with the chosen concept and refuses a pending choice", () => {
    const concept = { code_system: "icd10" as const, code: "E10", code_display: "Type 1 diabetes" };
    expect(recordUpdateBody(form({ coding: "replace", concept }), existing)).toMatchObject(concept);
    expect(() => recordUpdateBody(form({ coding: "choice_required" }), existing)).toThrow();
    expect(() => recordUpdateBody(form({ coding: "replace", concept: null }), existing)).toThrow();
  });

  it("codes a create only from a picked concept", () => {
    const plain = recordCreateBody(form({ title: " Asthma " }), "m1");
    expect(plain.title).toBe("Asthma");
    expect(plain).not.toHaveProperty("code");
    const concept = { code_system: "snomed" as const, code: "195967001", code_display: "Asthma" };
    expect(recordCreateBody(form({ title: "Asthma", concept }), "m1")).toMatchObject(concept);
  });

  it("starts a new record with an unknown date, never today", () => {
    const value = emptyRecordFormValue("note");
    expect(value.precision).toBe("unknown");
    expect(recordCreateBody(value, "m1")).toMatchObject({ date_precision: "unknown", occurred_on: null, occurred_year: null });
  });

  it("loads an existing year record from its resolved fields", () => {
    const value = recordFormValue({ ...existing, date_precision: "year", occurred_on: null, occurred_year: 2015,
      occurred_on_approximate: true });
    expect(value).toMatchObject({ precision: "year", occurred_year: "2015", occurred_on: "", approximate: true });
    expect(recordFormValue({ ...existing, date_precision: "unknown", occurred_on: null })).toMatchObject({ precision: "unknown" });
  });

  it.each(fixture.invalid_forms)("refuses %j", (input) => {
    expect(recordDateError(form({ ...input, precision: input.precision as RecordFormValue["precision"] })))
      .toBe(fixture.copy.invalid_date);
  });

  it("accepts valid dates", () => {
    expect(recordDateError(form({ precision: "unknown" }))).toBeNull();
    expect(recordDateError(form({ precision: "year", occurred_year: "2015", ended_on: "2015-03-01" }))).toBeNull();
    expect(recordDateError(form({ precision: "day", occurred_on: "2020-04-03", ended_on: "2020-04-03" }))).toBeNull();
  });

  it("keeps the fixture copy verbatim", () => {
    const { copy } = fixture;
    expect(RECORD_COPY).toMatchObject({
      precisionDay: copy.precision_day, precisionYear: copy.precision_year, precisionUnknown: copy.precision_unknown,
      approximate: copy.approximate, yearField: copy.year_field, dateUnknown: copy.date_unknown, around: copy.around,
      chooseCode: copy.choose_code, saveFreeText: copy.save_free_text, codingError: copy.coding_error,
      codingChoiceRequired: copy.coding_choice_required, invalidDate: copy.invalid_date,
      yearGroupUnknown: copy.year_group_unknown,
    });
  });
});

// Typed age at onset through the canonical editor model. The reserved detail keys never
// go back in `details`; the typed pair is authoritative.
describe("onset in the editor bodies", () => {
  const withOnset = {
    ...existing,
    onset_age_years: 42,
    onset_age_precision: "approximate" as const,
    details: { onset_age_years: "42", onset_age_precision: "approximate", note: "kept" },
  };

  it("starts unknown and loads a stored onset without the reserved keys in details", () => {
    expect(emptyRecordFormValue("condition")).toMatchObject({ onset: "unknown", onset_age: "" });
    expect(recordFormValue(withOnset)).toMatchObject({
      onset: "approximate", onset_age: "42", details: { note: "kept" },
    });
    expect(recordFormValue(withOnset).details).not.toHaveProperty("onset_age_years");
    // An old payload without the fields reads as unknown.
    expect(recordFormValue(existing)).toMatchObject({ onset: "unknown", onset_age: "" });
  });

  it("creates with the typed pair only when known", () => {
    expect(recordCreateBody(form({ title: "Asthma", onset: "years", onset_age: "7" }), "m1")).toMatchObject({
      onset_age_years: 7, onset_age_precision: "years",
    });
    const unknown = recordCreateBody(form({ title: "Asthma", onset: "unknown", onset_age: "7" }), "m1");
    expect(unknown).not.toHaveProperty("onset_age_years");
    expect(unknown).not.toHaveProperty("onset_age_precision");
    const smuggled = recordCreateBody(
      form({ type: "medication", title: "X", details: { onset_age_years: "9", dose: "5" } }), "m1");
    expect(smuggled.details).toEqual({ dose: "5" });
  });

  it("strips the reserved keys from an update's details and omits an unchanged onset", () => {
    const body = recordUpdateBody(recordFormValue(withOnset), withOnset);
    expect(body.details).toEqual({ note: "kept" });
    expect(body).not.toHaveProperty("onset_age_years");
    expect(body).not.toHaveProperty("onset_age_precision");
  });

  it("sends a changed onset, and a deliberate clear as null age + unknown", () => {
    const changed = recordUpdateBody({ ...recordFormValue(withOnset), onset: "years", onset_age: "43" }, withOnset);
    expect(changed).toMatchObject({ onset_age_years: 43, onset_age_precision: "years" });
    const cleared = recordUpdateBody({ ...recordFormValue(withOnset), onset: "unknown" }, withOnset);
    expect(JSON.parse(JSON.stringify(cleared))).toMatchObject({ onset_age_years: null, onset_age_precision: "unknown" });
    expect(Object.prototype.hasOwnProperty.call(cleared, "onset_age_years")).toBe(true);
  });

  it("refuses to save an incomplete known onset", () => {
    expect(recordFormSavable(form({ title: "Asthma", onset: "years", onset_age: "" }))).toBe(false);
    expect(recordFormSavable(form({ title: "Asthma", onset: "years", onset_age: "131" }))).toBe(false);
    expect(recordFormSavable(form({ title: "Asthma", onset: "approximate", onset_age: "130" }))).toBe(true);
  });
});

// The onset pair only rides a body when the editor actually shows the field.
describe("onset only where the field is shown", () => {
  it("drops a typed onset after switching to a type without the field", () => {
    const value = form({ title: "Amoxicillin", onset: "years", onset_age: "42", type: "medication" });
    const body = recordCreateBody(value, "m1");
    expect(body).not.toHaveProperty("onset_age_years");
    expect(body).not.toHaveProperty("onset_age_precision");
    // A hidden, half-typed onset never blocks Save either.
    expect(recordFormSavable(form({ title: "Amoxicillin", type: "medication", onset: "years", onset_age: "" }))).toBe(true);
  });

  it("keeps a stored known onset editable on a type that normally hides it", () => {
    const note = { ...existing, record_type: "note" as const, onset_age_years: 3, onset_age_precision: "years" as const };
    const value = { ...recordFormValue(note), onset: "approximate" as const, onset_age: "4" };
    expect(recordUpdateBody(value, note)).toMatchObject({ onset_age_years: 4, onset_age_precision: "approximate" });
    expect(recordFormSavable({ ...value, onset_age: "" }, note)).toBe(false);
  });

  it("never sends an onset change for a record whose editor hides the field", () => {
    const visit = { ...existing, record_type: "visit" as const };
    const value = { ...recordFormValue(visit), onset: "years" as const, onset_age: "42" };
    const body = recordUpdateBody(value, visit);
    expect(body).not.toHaveProperty("onset_age_years");
    expect(body).not.toHaveProperty("onset_age_precision");
  });
});
