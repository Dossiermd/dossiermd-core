import { recordEndDate } from "@/components/recordEndDate";
import {
  onsetFormError,
  onsetPrecisionOf,
  parseOnsetAge,
  showsOnsetField,
  stripReservedOnsetKeys,
  type OnsetPrecision,
} from "./recordOnset";
import type { Schemas } from "./schema";
import type { InheritancePattern, MedicalRecord, RecordType, TaxonomySystem } from "./types";
import { formatDate, today as todayIso } from "./utils";

/** Human label for a taxonomy system code ("ICD-10", "SNOMED CT"). */
export function taxonomyLabel(system: TaxonomySystem | null | undefined): string {
  switch (system) {
    case "icd10":
      return "ICD-10";
    case "snomed":
      return "SNOMED CT";
    case "loinc":
      return "LOINC";
    default:
      return system ?? "";
  }
}

/**
 * The "official coded term" line for a record matched to a medical code, e.g.
 * "Coded as ICD-10 E11.9 — Type 2 diabetes mellitus without complications".
 * Returns null when the record carries no code (free-text only). The official
 * description (display) is appended only when present.
 */
export function codedTermLabel(
  system: TaxonomySystem | null | undefined,
  code: string | null | undefined,
  display: string | null | undefined,
): string | null {
  if (!code) return null;
  const head = `Coded as ${taxonomyLabel(system)} ${code}`.trim();
  return display ? `${head} — ${display}` : head;
}

/*
 * Record dates, vocabulary and the editor model.
 *
 * TWINS: Android `ui/Records.kt` ↔ iOS `UI/Records.swift` — same names, same rules. All three
 * suites read ONE fixture, `tests/fixtures/record_dates_v1.json` (also checked against the
 * server by `tests/test_record_dates_fixture.py`). Change the three together.
 *
 * A record's date has a precision: an exact `day` (`occurred_on`), a `year` only
 * (`occurred_year`, never stored or shown as 1 January), or `unknown`. Approximation applies to
 * a day or a year. Old payloads without `date_precision` read as day when they carry a date,
 * else unknown. Pure apart from the account-format date formatter (a viewer build input).
 */

export type RecordDatePrecision = "day" | "year" | "unknown";

/** The archive-compatible date fields a record carries; every field may be absent. */
export interface RecordDateFields {
  date_precision?: RecordDatePrecision | string | null;
  occurred_on?: string | null;
  occurred_year?: number | null;
  occurred_on_approximate?: boolean | null;
  ended_on?: string | null;
}

/** Exact copy shared with the native twins (fixture `copy`). */
export const RECORD_COPY = {
  precisionDay: "Date",
  precisionYear: "Year only",
  precisionUnknown: "I don't know",
  approximate: "Approximate",
  yearField: "Year",
  dateUnknown: "Date unknown",
  around: "Around",
  chooseCode: "Choose a matching code",
  saveFreeText: "Save as free text",
  codingError: "Couldn't load coded suggestions. Try again, or save as free text.",
  codingChoiceRequired: "This name changed. Choose a matching code, or save as free text.",
  invalidDate:
    "Choose a valid date: a full date, a year between 1 and 9999, or I don't know. The end can't be before the start.",
  yearGroupUnknown: "Date unknown",
} as const;

function validYear(year: unknown): year is number {
  return typeof year === "number" && Number.isInteger(year) && year >= 1 && year <= 9999;
}

function resolvedPrecision(record: RecordDateFields): string {
  return record.date_precision ?? (record.occurred_on ? "day" : "unknown");
}

const padYear = (year: number) => String(year).padStart(4, "0");

/** The start date of a record: "2015", "Around 2015", the account-formatted day ("~" when
 *  approximate), or "Date unknown". Never invents a day for a year. */
export function recordDateLabel(record: RecordDateFields): string {
  const precision = resolvedPrecision(record);
  const approximate = record.occurred_on_approximate === true;
  if (precision === "year" && validYear(record.occurred_year)) {
    const year = padYear(record.occurred_year);
    return approximate ? `${RECORD_COPY.around} ${year}` : year;
  }
  if (precision === "day" && record.occurred_on) {
    const day = formatDate(record.occurred_on);
    return approximate ? `~${day}` : day;
  }
  return RECORD_COPY.dateUnknown;
}

/** The start label plus " – <account-formatted end>" when the record has an end date. */
export function recordDateRangeLabel(record: RecordDateFields): string {
  const start = recordDateLabel(record);
  return record.ended_on ? `${start} – ${formatDate(record.ended_on)}` : start;
}

export type RecordDateGroup =
  | { kind: "day"; date: string }
  | { kind: "year"; year: number }
  | { kind: "unknown" };

/** Where a record belongs on a timeline: its day, its year (no day), or the unknown group. */
export function recordDateGroup(record: RecordDateFields): RecordDateGroup {
  const precision = resolvedPrecision(record);
  if (precision === "day" && record.occurred_on) return { kind: "day", date: record.occurred_on };
  if (precision === "year" && validYear(record.occurred_year)) return { kind: "year", year: record.occurred_year };
  return { kind: "unknown" };
}

export interface RecordVocabulary {
  titleExample: string;
  dateLabel: string;
  statusFallback: string;
}

const VOCABULARY: Record<RecordType, RecordVocabulary> = {
  condition: { titleExample: "e.g. Type 2 diabetes", dateLabel: "Diagnosed", statusFallback: "Ongoing" },
  allergy: { titleExample: "e.g. Penicillin allergy", dateLabel: "First noticed", statusFallback: "Recorded allergy" },
  intolerance: { titleExample: "e.g. Lactose intolerance", dateLabel: "First noticed", statusFallback: "Recorded intolerance" },
  procedure: { titleExample: "e.g. Knee replacement", dateLabel: "Procedure date", statusFallback: "Procedure" },
  note: { titleExample: "e.g. Questions for my next appointment", dateLabel: "Note date", statusFallback: "Note" },
  visit: { titleExample: "e.g. Cardiology appointment", dateLabel: "Visit date", statusFallback: "Visit" },
  incident: { titleExample: "e.g. Fall at home", dateLabel: "Incident date", statusFallback: "Incident" },
  family_history: { titleExample: "e.g. Family history of asthma", dateLabel: "Recorded date", statusFallback: "Family history" },
  medication: { titleExample: "e.g. Amoxicillin", dateLabel: "Started", statusFallback: "Current" },
  lab_result: { titleExample: "e.g. Blood count", dateLabel: "Test date", statusFallback: "Test result" },
  immunization: { titleExample: "e.g. Flu vaccination", dateLabel: "Given", statusFallback: "Immunization" },
};

/** The per-type title example, date label and status fallback. */
export function recordVocabulary(type: RecordType | string): RecordVocabulary {
  return VOCABULARY[type as RecordType] ?? { titleExample: "", dateLabel: RECORD_COPY.precisionDay, statusFallback: "Record" };
}

/** A record's status word. `today` is the account-zone ISO date. Notes and procedures never
 *  read "Active". */
export function recordStatus(
  record: { record_type: RecordType | string; ended_on?: string | null; details?: Record<string, unknown> | null },
  today: string = todayIso(),
): string {
  const ended = !!record.ended_on && record.ended_on <= today;
  switch (record.record_type) {
    case "condition":
    case "allergy":
    case "intolerance":
      return ended ? "Resolved" : recordVocabulary(record.record_type).statusFallback;
    case "medication":
      return ended ? "Ended" : "Current";
    case "procedure": {
      const outcome = record.details?.outcome;
      return typeof outcome === "string" && outcome.trim() ? outcome.trim() : "Procedure";
    }
    default:
      return recordVocabulary(record.record_type).statusFallback;
  }
}

/** How a full-editor save treats the record's saved code. */
export type RecordCodingState = "preserve" | "replace" | "clear" | "choice_required";

/** Title comparison for coding decisions: trim, collapse whitespace, lowercase. */
export function sameRecordTitle(a: string, b: string): boolean {
  const normalise = (value: string) => value.trim().replace(/\s+/g, " ").toLowerCase();
  return normalise(a) === normalise(b);
}

/** The coding state after the person edits the title. A deliberate replace/clear stands; a
 *  material rename of a CODED record asks for a choice; an unchanged (or case/space-only) title
 *  keeps the saved code. A catalogue failure never reaches this. */
export function codingAfterTitleEdit(
  state: RecordCodingState,
  hasCode: boolean,
  original: string,
  edited: string,
): RecordCodingState {
  if (state === "replace" || state === "clear") return state;
  if (sameRecordTitle(original, edited)) return "preserve";
  return hasCode ? "choice_required" : "preserve";
}

/** A chosen catalogue concept, as the three coding fields. */
export interface RecordCoding {
  code_system: TaxonomySystem;
  code: string;
  code_display: string;
}

/** The canonical record editor's state (web `RecordForm`). `occurred_year` is the text typed. */
export interface RecordFormValue {
  type: RecordType;
  title: string;
  body: string;
  precision: RecordDatePrecision;
  occurred_on: string;
  occurred_year: string;
  approximate: boolean;
  ended_on: string;
  hereditary: boolean;
  pattern: InheritancePattern;
  /** undefined = the family's privacy default (create only). */
  priv: boolean | undefined;
  details: Record<string, string>;
  coding: RecordCodingState;
  /** The catalogue concept the person picked (create: coded when set; edit: used by replace). */
  concept: RecordCoding | null;
  /** Age at onset (lib/recordOnset.ts): its precision and the age as typed. */
  onset: OnsetPrecision;
  onset_age: string;
}

/** A NEW record: date unknown (never today), nothing coded. */
export function emptyRecordFormValue(type: RecordType, title = ""): RecordFormValue {
  return {
    type, title, body: "", precision: "unknown", occurred_on: "", occurred_year: "",
    approximate: false, ended_on: "", hereditary: false, pattern: "unknown", priv: undefined,
    details: {}, coding: "preserve", concept: null, onset: "unknown", onset_age: "",
  };
}

/** The editor state for an existing record, from its resolved date fields. */
export function recordFormValue(existing: MedicalRecord): RecordFormValue {
  const group = recordDateGroup(existing);
  return {
    type: existing.record_type,
    title: existing.title,
    body: existing.body ?? "",
    precision: group.kind,
    occurred_on: existing.occurred_on ?? "",
    occurred_year: validYear(existing.occurred_year) ? String(existing.occurred_year) : "",
    approximate: group.kind !== "unknown" && existing.occurred_on_approximate === true,
    ended_on: existing.ended_on ?? "",
    hereditary: existing.is_hereditary,
    pattern: existing.inheritance_pattern ?? "unknown",
    priv: existing.exclude_from_processing,
    // The reserved onset keys never ride `details` back; the typed pair below is authoritative.
    details: stripReservedOnsetKeys(existing.details),
    coding: "preserve",
    concept: null,
    onset: onsetPrecisionOf(existing),
    onset_age: onsetPrecisionOf(existing) === "unknown" ? "" : String(existing.onset_age_years),
  };
}

/** A typed year: one to four base-10 ASCII digits, 1..9999, nothing trimmed; else null.
 * Twins: Android `ui/Records.kt` / iOS `UI/Records.swift` `parseRecordYear`, fixture `years`. */
export function parseRecordYear(text: string): number | null {
  if (!/^[0-9]{1,4}$/.test(text)) return null;
  const year = parseInt(text, 10);
  return validYear(year) ? year : null;
}

/** Record types whose title comes from the coded condition/allergy catalogue (an intolerance
 * searches the allergy list). Twins: Android `ui/Records.kt` / iOS `UI/Records.swift`. */
export const isCodeableRecordType = (type: string): boolean =>
  type === "condition" || type === "allergy" || type === "intolerance";

const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;

/** The invalid-date copy, or null when the editor's dates can be saved. */
export function recordDateError(value: RecordFormValue): string | null {
  const end = recordEndDate(value.type, value.ended_on);
  if (value.precision === "day") {
    if (!ISO_DAY.test(value.occurred_on)) return RECORD_COPY.invalidDate;
    if (end && end < value.occurred_on) return RECORD_COPY.invalidDate;
  } else if (value.precision === "year") {
    const year = parseRecordYear(value.occurred_year);
    if (year === null) return RECORD_COPY.invalidDate;
    if (end && parseInt(end.slice(0, 4), 10) < year) return RECORD_COPY.invalidDate;
  }
  return null;
}

// openapi-typescript marks server-defaulted fields required; the create request may omit them
// (an omitted `exclude_from_processing` takes the family's privacy default).
type RecordCreateDefaults = "exclude_from_processing" | "is_hereditary" | "occurred_on_approximate" | "onset_age_precision";
export type RecordCreateBody = Omit<Schemas["RecordCreate"], RecordCreateDefaults> &
  Partial<Pick<Schemas["RecordCreate"], RecordCreateDefaults>>;

type DateBody = Pick<Schemas["RecordCreate"], "date_precision" | "occurred_on" | "occurred_year" | "occurred_on_approximate" | "ended_on">;

/** Only the selected mode's fields; the others go as explicit nulls (unknown is never approximate). */
function recordDateBody(value: RecordFormValue): Required<DateBody> {
  const ended_on = recordEndDate(value.type, value.ended_on);
  if (value.precision === "day") {
    return { date_precision: "day", occurred_on: value.occurred_on || null, occurred_year: null,
      occurred_on_approximate: value.approximate, ended_on };
  }
  if (value.precision === "year") {
    return { date_precision: "year", occurred_on: null, occurred_year: parseRecordYear(value.occurred_year),
      occurred_on_approximate: value.approximate, ended_on };
  }
  return { date_precision: "unknown", occurred_on: null, occurred_year: null, occurred_on_approximate: false, ended_on };
}

const DETAIL_KEYS: Partial<Record<RecordType, readonly string[]>> = {
  medication: ["dose", "dose_unit", "frequency", "route", "prescriber", "intake_timing"],
  allergy: ["reaction", "severity", "pattern"],
  intolerance: ["reaction", "severity", "pattern"],
  procedure: ["surgeon", "facility", "body_site", "outcome", "follow_up"],
  incident: ["injury", "er_visit"],
};

const filled = (details: Record<string, string>, keys?: readonly string[]) =>
  Object.fromEntries(Object.entries(details).filter(([k, v]) => v !== "" && (!keys || keys.includes(k))));

type OnsetBody = { onset_age_years: number | null; onset_age_precision: OnsetPrecision };

/** The typed onset pair: a known age with its precision, else null age + unknown. */
function recordOnsetBody(value: RecordFormValue): OnsetBody {
  const age = value.onset === "unknown" ? null : parseOnsetAge(value.onset_age);
  return age === null
    ? { onset_age_years: null, onset_age_precision: "unknown" }
    : { onset_age_years: age, onset_age_precision: value.onset };
}

/** POST body for a new record. Coded only when a catalogue concept was picked; the onset pair
 *  only when it is known. */
export function recordCreateBody(value: RecordFormValue, memberId: string): RecordCreateBody {
  const details = stripReservedOnsetKeys(filled(value.details, DETAIL_KEYS[value.type] ?? []));
  // Only when the editor shows the field: an age typed before switching to a type without it
  // (condition → medication) never rides along.
  const onset = showsOnsetField(value.type) ? recordOnsetBody(value) : null;
  return {
    member_id: memberId,
    record_type: value.type,
    title: value.title.trim(),
    body: value.body || null,
    ...recordDateBody(value),
    is_hereditary: value.hereditary,
    inheritance_pattern: value.hereditary ? value.pattern : null,
    ...(value.priv === undefined ? {} : { exclude_from_processing: value.priv }),
    ...(value.concept ? { ...value.concept } : {}),
    ...(Object.keys(details).length ? { details } : {}),
    ...(!onset || onset.onset_age_precision === "unknown" ? {} : onset),
  };
}

/** Whether the full editor can save this coding decision. */
export const recordCodingSubmittable = (value: RecordFormValue) =>
  value.coding !== "choice_required" && !(value.coding === "replace" && !value.concept);

/** PATCH body for the full editor: every date field explicit (nulls included); coding omitted
 *  to keep, three nulls to clear, the chosen concept to replace. Throws while a choice is due.
 *  The onset pair goes only when it changed (a clear is null age + "unknown"), so an untouched
 *  stored onset — even a malformed legacy one — is left as it is. */
export function recordUpdateBody(value: RecordFormValue, existing: MedicalRecord): Schemas["RecordUpdate"] {
  if (!recordCodingSubmittable(value)) throw new Error("record coding choice required");
  const coding =
    value.coding === "clear" ? { code_system: null, code: null, code_display: null }
      : value.coding === "replace" && value.concept ? { ...value.concept }
        : {};
  return {
    title: value.title.trim() || existing.title,
    body: value.body || null,
    ...recordDateBody(value),
    is_hereditary: value.hereditary,
    inheritance_pattern: value.hereditary ? value.pattern : null,
    exclude_from_processing: value.priv ?? existing.exclude_from_processing,
    details: stripReservedOnsetKeys(filled(value.details)),
    ...coding,
    ...onsetChange(value, existing),
  };
}

function onsetChange(value: RecordFormValue, existing: MedicalRecord): OnsetBody | Record<string, never> {
  if (!showsOnsetField(value.type, existing)) return {};
  const next = recordOnsetBody(value);
  const before = onsetPrecisionOf(existing);
  const beforeAge = before === "unknown" ? null : (existing.onset_age_years ?? null);
  return next.onset_age_precision === before && next.onset_age_years === beforeAge ? {} : next;
}

/** Save is offered only for a named record with valid dates and a decided coding. */
export const recordFormSavable = (value: RecordFormValue, existing?: MedicalRecord) =>
  !!value.title.trim() && recordDateError(value) === null && recordCodingSubmittable(value) &&
  (!showsOnsetField(value.type, existing) || onsetFormError(value.onset, value.onset_age) === null);
