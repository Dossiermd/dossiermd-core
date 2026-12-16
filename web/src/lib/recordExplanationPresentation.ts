import { formatDate, titleCase } from "@/lib/utils";
import type { Schemas } from "@/lib/schema";
import { documentName } from "@/lib/documents";
import { recordDateLabel } from "@/lib/records";

type Statement = Schemas["ExplanationStatement"];
type Term = Schemas["ExplainedTerm"];
type Source = Schemas["SourceSnapshot"];

const TECHNICAL_FIELDS = new Set([
  "id",
  "member_id",
  "family_id",
  "document_id",
  "collection_id",
  "created_at",
  "updated_at",
  "content_version",
  "parse_status",
  "exclude_from_processing",
  "excluded_from_processing",
  "occurred_on_approximate",
  "flag_source",
  "report_flag",
  "code_system",
  "code",
  "date_precision",
  "occurred_year",
]);

const FIELD_LABELS: Record<string, string> = {
  analyte: "Test",
  body: "Recorded text",
  dose: "Dose",
  dose_unit: "Dose unit",
  ended_on: "End date",
  fasting: "Fasting",
  flag: "Recorded flag",
  form: "Form",
  frequency: "Frequency",
  intake_timing: "How it was taken",
  lab_name: "Laboratory",
  notes: "Notes",
  prescriber: "Prescriber",
  ref_high: "Recorded upper reference",
  ref_low: "Recorded lower reference",
  // Shown as the stored word ("report" / "user" / "suggested"). TWIN: Android/iOS explanation labels.
  ref_source: "Reference range source",
  ref_text: "Recorded reference",
  route: "Route",
  source_url: "Recorded source",
  started_on: "Start date",
  status: "Recorded status",
  storage: "Storage",
  timing: "Timing",
  title: "Title",
  value_text: "Recorded value text",
};

const COMPARISON_REASON_COPY: Record<Schemas["ComparisonReason"], string> = {
  chronology_unknown: "The dates do not establish which record came earlier.",
  chronology_equal: "The records have the same date, so they do not establish an earlier and later result.",
  chronology_reversed: "The selected earlier record is dated after the current record.",
  incompatible_sources: "These selected record types cannot be compared directly.",
  identity_not_established: "The selected entries cannot be confirmed as the same clinical item.",
  ambiguous_match: "More than one selected item could be a match.",
  incompatible_units: "The recorded units are different and were not converted.",
  partial_coverage: "Only part of one or both records was selected or available.",
  unsupported_numeric_precision: "A selected number is too large for every reader to compare safely.",
  not_recorded_in_selection: "Not recorded in this selection",
  text_only: "This compares literal selected text only.",
};

export function recordExplanationValue(value: unknown): string {
  if (value instanceof SelectedNumber) return value.token;
  if (value === null || value === undefined || value === "") return "Not recorded";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "string" || typeof value === "number") return String(value);
  return selectedJSONText(value);
}

export function recordExplanationFieldLabel(key: string): string {
  return FIELD_LABELS[key] ?? key.replace(/_/g, " ").replace(/^\w/, character => character.toUpperCase());
}

export function showRecordExplanationField(key: string): boolean {
  return !TECHNICAL_FIELDS.has(key);
}

export function recordExplanationTitle(source: Source): { title: string; exactFilename: string | null } {
  if (source.source.kind !== "document") return { title: source.title, exactFilename: null };
  // Selected copies omit file metadata; their saved title is the display label.
  if (source.coverage.scope === "selected_passages" && typeof source.canonical.filename !== "string") {
    return { title: source.title, exactFilename: null };
  }
  const filename = typeof source.canonical.filename === "string" ? source.canonical.filename : source.title;
  if (typeof source.canonical.display_name === "string") {
    return { title: documentName({ filename, display_name: source.canonical.display_name }), exactFilename: filename };
  }
  const withoutExtension = filename.replace(/\.[^./\\]+$/, "");
  const title = withoutExtension.replace(/[_-]+/g, " ").replace(/\s+/g, " ").trim();
  return { title: title && !/^\.+$/.test(title) ? title : "Document", exactFilename: filename };
}

export type RecordExplanationSection = {
  key: "summary" | "terms" | "next_steps" | "uncertainty" | "questions" | "connections";
  label: string;
};

export function recordExplanationSections(
  statements: Statement[],
  terms: Term[],
  primaryKind: Schemas["SourceRef"]["kind"],
): RecordExplanationSection[] {
  const labels: Record<RecordExplanationSection["key"], string> = {
    summary: "What this record says",
    terms: "Terms explained",
    next_steps: primaryKind === "document" ? "Plan recorded in the document" : "Plan recorded in this record",
    uncertainty: "What remains unclear",
    questions: "Questions to take to an appointment",
    connections: "Related-source connections",
  };
  const order: RecordExplanationSection["key"][] = [
    "summary", "terms", "next_steps", "uncertainty", "questions", "connections",
  ];
  return order
    .filter(key => key === "terms" ? terms.length > 0 : statements.some(statement => statement.section === key))
    .map(key => ({ key, label: labels[key] }));
}

export function recordExplanationEvidenceNumbers(sources: Source[]): Map<string, number> {
  const numbers = new Map<string, number>();
  for (const source of sources) {
    for (const block of source.blocks) {
      if (!numbers.has(block.id)) numbers.set(block.id, numbers.size + 1);
    }
  }
  return numbers;
}

export function comparisonReasonText(reason: Schemas["ComparisonReason"]): string {
  return COMPARISON_REASON_COPY[reason];
}

// Twins: Android/iOS explanationDate. Old partial artifacts have no reliable date typing; an
// explicit canonical year/unknown record is shown as itself, never as a day.
export function recordExplanationDate(source: Source): string {
  const precision = source.canonical.date_precision;
  if (source.source.kind === "record" && (precision === "year" || precision === "unknown")) {
    return recordDateLabel({
      date_precision: precision,
      occurred_year: typeof source.canonical.occurred_year === "number" ? source.canonical.occurred_year : null,
      occurred_on: source.occurred_on,
      occurred_on_approximate: source.canonical.occurred_on_approximate === true,
    });
  }
  if (!source.occurred_on) return "Date not recorded";
  const date = formatDate(source.occurred_on);
  if (source.canonical.occurred_on_approximate === true) return `${date} (approximate)`;
  return source.coverage.scope === "selected_passages" ? `${date} (date certainty unavailable)` : date;
}

// Twins: Android/iOS explanationSourceValue. Unknown values remain verbatim.
export function recordExplanationSourceValue(value: string): string {
  const labels: Record<string, string> = {
    lab_import: "Lab import", manual: "Manually recorded", document: "Document",
    health_connect: "Health Connect", healthkit: "Apple Health",
  };
  return Object.prototype.hasOwnProperty.call(labels, value) ? labels[value] : value;
}

type Evidence = Schemas["EvidenceBlock"];
export type ReadableExplanationFact = { label: string; value: string; evidence: Evidence; document: boolean };
const TYPED_SCALARS = new Set(["fasting", "dose", "ref_low", "ref_high", "value", "ended_on"]);
const ENUM_FIELDS = new Set(["frequency", "intake_timing", "route", "status", "timing", "form", "flag"]);

// Display-only token preservation. JSON.parse validates syntax, but its rounded numbers
// never supply display values. Comparison semantic validation remains independent.
class SelectedNumber {
  constructor(readonly token: string) {}
}
function selectedJSON(payload: string): unknown {
  JSON.parse(payload);
  const tokens = payload.match(/"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null|[{}\[\]:,]/g)!;
  let index = 0;
  function value(): unknown {
    const token = tokens[index++];
    if (token === "{") {
      const entries: Array<[string, unknown]> = [];
      while (tokens[index] !== "}") {
        const key = JSON.parse(tokens[index++]) as string;
        index++; // colon, already validated
        entries.push([key, value()]);
        if (tokens[index] === ",") index++;
      }
      index++;
      return Object.fromEntries(entries);
    }
    if (token === "[") {
      const items: unknown[] = [];
      while (tokens[index] !== "]") {
        items.push(value());
        if (tokens[index] === ",") index++;
      }
      index++;
      return items;
    }
    return /^-?\d/.test(token) ? new SelectedNumber(token) : JSON.parse(token);
  }
  return value();
}
function selectedJSONText(value: unknown): string {
  if (value instanceof SelectedNumber) return value.token;
  if (Array.isArray(value)) return `[${value.map(selectedJSONText).join(",")}]`;
  if (value && typeof value === "object") return `{${Object.entries(value).map(([key, item]) => `${JSON.stringify(key)}:${selectedJSONText(item)}`).join(",")}}`;
  return JSON.stringify(value);
}

/** Only selected blocks supply facts; canonical reconciles scalar types, never values. */
export function recordExplanationFacts(block: Evidence, source?: Source): ReadableExplanationFact[] {
  const parts = block.field_path?.split("/").filter(Boolean) ?? [], key = parts[0] ?? block.label;
  if (!showRecordExplanationField(key)) return [];
  const prefix = `${key}: `, prefixed = block.source.kind !== "document" && block.text.startsWith(prefix);
  const payload = prefixed ? block.text.slice(prefix.length) : block.text;
  const fact = (label: string, value: unknown): ReadableExplanationFact => ({label, value: recordExplanationValue(value), evidence: block, document: block.source.kind === "document"});
  const structured = block.source.kind === "record" && parts.length === 1 && key === "details"
    || block.source.kind === "lab_panel" && parts.length === 2 && key === "results" && /^\d+$/.test(parts[1])
    || block.source.kind === "supplement" && (parts.length === 1 && key === "nutrients" || parts.length === 2 && key === "spans" && /^\d+$/.test(parts[1]));
  if (prefixed && structured) {
    try {
      const parsed = selectedJSON(payload);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed) && !(parsed instanceof SelectedNumber)) {
        const item = parsed as Record<string, unknown>;
        if (block.source.kind === "lab_panel" && typeof item.analyte === "string") {
          const value = item.value ?? item.value_text;
          const distinct = item.value != null && item.value_text != null && recordExplanationValue(item.value_text) !== recordExplanationValue(item.value);
          const omitted = new Set(["analyte", "value", "unit", ...(distinct ? [] : ["value_text"])]);
          const unit = item.unit == null || item.unit === "" ? "" : ` ${recordExplanationValue(item.unit)}`;
          return [fact(item.analyte.toUpperCase(), `${recordExplanationValue(value)}${unit}`), ...Object.entries(item).filter(([field]) => !omitted.has(field) && showRecordExplanationField(field)).map(([field, value]) => fact(recordExplanationFieldLabel(field), field === "source" && typeof value === "string" ? recordExplanationSourceValue(value) : value))];
        }
        return Object.entries(item).filter(([field]) => showRecordExplanationField(field)).map(([field, value]) => fact(recordExplanationFieldLabel(field), field === "source" && typeof value === "string" ? recordExplanationSourceValue(value) : value));
      }
      return [fact(recordExplanationFieldLabel(key), parsed)];
    } catch { /* Keep malformed selected text verbatim. */ }
  }
  let value: unknown = payload;
  if (block.source.kind !== "document" && prefixed) {
    const canonical = source?.canonical;
    if (canonical && Object.prototype.hasOwnProperty.call(canonical, key) && JSON.stringify(canonical[key]) === payload && (canonical[key] === null || typeof canonical[key] === "boolean")) value = canonical[key];
    else if (canonical && typeof canonical[key] === "string" && canonical[key] === payload) value = payload;
    else if (TYPED_SCALARS.has(key)) {
      try { const parsed = selectedJSON(payload); if (parsed === null || typeof parsed === "boolean" || parsed instanceof SelectedNumber) value = parsed; } catch { /* literal */ }
    }
    if (key === "source") value = recordExplanationSourceValue(payload);
    else if (ENUM_FIELDS.has(key)) value = titleCase(payload);
  }
  return [fact(block.source.kind === "document" ? block.label : recordExplanationFieldLabel(key), value)];
}
