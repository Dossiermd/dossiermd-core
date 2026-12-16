import type { Schemas } from "@/lib/schema";

type Source = Schemas["SourceSnapshot"];
type Block = Schemas["EvidenceBlock"];
type Comparison = Schemas["RecordComparison"];
type Reason = Schemas["ComparisonReason"];

const OMIT = new Set([
  "id", "member_id", "created_at", "updated_at", "document_id", "collection_id",
  "exclude_from_processing", "excluded_from_processing", "content_version", "occurred_on",
  "occurred_on_approximate", "collected_on", "started_on", "record_type", "code_system",
  "code", "kind", "date_precision", "occurred_year",
]);
const MAX_SAFE_JSON_INTEGER = 9_007_199_254_740_991;

function typedJsonEqual(left: unknown, right: unknown): boolean {
  if (typeof left === "number" || typeof right === "number") {
    return typeof left === "number" && typeof right === "number"
      && Number.isFinite(left) && Number.isFinite(right) && left === right;
  }
  if (left === null || right === null) return left === null && right === null;
  if (typeof left !== typeof right) return false;
  if (typeof left === "string" || typeof left === "boolean") return left === right;
  if (Array.isArray(left) || Array.isArray(right)) {
    return Array.isArray(left) && Array.isArray(right) && left.length === right.length
      && left.every((value, index) => typedJsonEqual(value, right[index]));
  }
  if (typeof left === "object" && typeof right === "object") {
    const leftObject = left as Record<string, unknown>, rightObject = right as Record<string, unknown>;
    const leftKeys = Object.keys(leftObject), rightKeys = Object.keys(rightObject);
    return leftKeys.length === rightKeys.length
      && leftKeys.every(key => Object.prototype.hasOwnProperty.call(rightObject, key)
        && typedJsonEqual(leftObject[key], rightObject[key]));
  }
  return false;
}

function pythonTruthy(value: unknown): boolean {
  if (value == null || value === false || value === 0 || value === "") return false;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value as Record<string, unknown>).length > 0;
  return true;
}

function get(value: Record<string, unknown>, key: string): unknown {
  return value[key] ?? null;
}

function containsUnsupportedNumericPrecision(value: unknown): boolean {
  if (typeof value === "number") return Math.abs(value) > MAX_SAFE_JSON_INTEGER;
  if (Array.isArray(value)) return value.some(containsUnsupportedNumericPrecision);
  if (value !== null && typeof value === "object") {
    return Object.values(value as Record<string, unknown>).some(containsUnsupportedNumericPrecision);
  }
  return false;
}

function fields(source: Source): Map<string, Block[]> {
  const found = new Map<string, Block[]>();
  for (const block of source.blocks) {
    const path = block.field_path ?? "";
    found.set(path, [...(found.get(path) ?? []), block]);
  }
  return found;
}

function canonicalValue(source: Source, path: string): unknown {
  const parts = path.replace(/^\/+|\/+$/g, "").split("/");
  let value: unknown = source.canonical[parts[0]] ?? null;
  if (parts.length === 2 && Array.isArray(value) && /^\d+$/.test(parts[1])) {
    value = value[Number(parts[1])] ?? null;
  }
  return value;
}

function selectedUnsupportedNumericPrecision(source: Source): boolean {
  return [...fields(source).keys()].some(path => containsUnsupportedNumericPrecision(canonicalValue(source, path)));
}

function selectedValue(source: Source, path: string, blocks: Block[]): unknown {
  const parts = path.replace(/^\/+|\/+$/g, "").split("/");
  const value = canonicalValue(source, path);
  const text = blocks.map(block => block.text).join("");
  const prefix = `${parts[0]}: `;
  if (!text.startsWith(prefix)) return null;
  const literal = text.slice(prefix.length);
  if (typeof value === "string") return literal === value ? value : null;
  try {
    return typedJsonEqual(JSON.parse(literal), value) ? value : null;
  } catch {
    return null;
  }
}

function identity(source: Source): unknown[] | null {
  const sourceFields = fields(source);
  const value = (key: string) => selectedValue(source, `/${key}`, sourceFields.get(`/${key}`) ?? []);
  if (source.source.kind === "record") {
    const code = value("code"), system = value("code_system");
    if (pythonTruthy(code) || pythonTruthy(system)) return pythonTruthy(code) && pythonTruthy(system) ? [system, code] : null;
    const title = value("title");
    return typeof title === "string" && title.trim() ? [title] : null;
  }
  const name = value("name"), kind = value("kind");
  if (typeof name !== "string" || !name.trim() || !pythonTruthy(kind)) return null;
  return [kind, name, value("unii_code"), value("form"), value("route")];
}

function objectValue(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function withoutId(value: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(value).filter(([key]) => key !== "id"));
}

function codePointCompare(left: string, right: string): number {
  const a = [...left], b = [...right];
  for (let index = 0; index < Math.min(a.length, b.length); index += 1) {
    const difference = a[index].codePointAt(0)! - b[index].codePointAt(0)!;
    if (difference) return difference;
  }
  return a.length - b.length;
}

/** Mirrors app/services/record_explanations/comparison.py over saved selected snapshots. */
export function buildRecordComparison(sources: Source[]): Comparison {
  if (sources.length !== 2 || sources.some(source => !source.blocks.length)) {
    throw new Error("comparison requires selected evidence from two sources");
  }
  const [right, left] = sources;
  if (right.family_id !== left.family_id || right.member_id !== left.member_id) {
    throw new Error("comparison sources must belong to the same person and family");
  }
  if (right.source.kind === left.source.kind && right.source.id === left.source.id) {
    throw new Error("comparison sources must be distinct");
  }

  let limitation: Reason | null = null;
  const typeField = right.source.kind === "document" ? "document_type" : right.source.kind === "lab_panel" ? "panel_type" : null;
  if (right.source.kind !== left.source.kind || right.record_type !== left.record_type || (typeField !== null && !typedJsonEqual(get(right.canonical, typeField), get(left.canonical, typeField)))) {
    limitation = "incompatible_sources";
  } else if (!left.occurred_on || !right.occurred_on || sources.some(source => pythonTruthy(get(source.canonical, "occurred_on_approximate")))) {
    limitation = "chronology_unknown";
  } else if (left.occurred_on === right.occurred_on) {
    limitation = "chronology_equal";
  } else if (left.occurred_on > right.occurred_on) {
    limitation = "chronology_reversed";
  } else if (sources.some(source => source.coverage.completeness !== "complete" || source.coverage.text_truncated || source.coverage.scope === "selected_passages")) {
    limitation = "partial_coverage";
  } else if (sources.some(selectedUnsupportedNumericPrecision)) {
    limitation = "unsupported_numeric_precision";
  } else if (["record", "supplement"].includes(right.source.kind) && (identity(right) === null || !typedJsonEqual(identity(right), identity(left)))) {
    limitation = "identity_not_established";
  }

  const item = (
    label: string,
    leftBlocks: Block[],
    rightBlocks: Block[],
    leftValue: unknown = null,
    rightValue: unknown = null,
    suppliedReason: Reason | null = null,
    textOnly = false,
  ): Schemas["ComparisonItem"] => {
    let reason = limitation ?? suppliedReason;
    if (reason === null && (!leftBlocks.length || !rightBlocks.length || leftValue === null || rightValue === null)) {
      reason = "not_recorded_in_selection";
    }
    return {
      label: [...label].slice(0, 200).join("") || "Recorded field",
      status: reason ? "cannot_compare" : typedJsonEqual(leftValue, rightValue) ? "same" : "changed",
      reason: reason ?? (textOnly ? "text_only" : null),
      left_evidence_ids: leftBlocks.map(block => block.id),
      right_evidence_ids: rightBlocks.map(block => block.id),
    };
  };

  if (limitation) return { method: "literal_fields_v1", items: [item("Selected records", left.blocks, right.blocks)] };
  if (right.source.kind === "document") {
    return { method: "literal_fields_v1", items: [item(
      "Selected text", left.blocks, right.blocks,
      left.blocks.map(block => block.text).join(""),
      right.blocks.map(block => block.text).join(""),
      null, true,
    )] };
  }
  if (right.source.kind === "lab_panel") {
    const labs = (source: Source) => {
      const found = new Map<string, Array<{ value: unknown; blocks: Block[] }>>();
      for (const [path, blocks] of fields(source)) {
        if (!path.startsWith("/results/")) continue;
        const value = selectedValue(source, path, blocks);
        const analyte = objectValue(value) && typeof value.analyte === "string" && value.analyte ? value.analyte : "Recorded test";
        found.set(analyte, [...(found.get(analyte) ?? []), { value, blocks }]);
      }
      return found;
    };
    const leftLabs = labs(left), rightLabs = labs(right);
    const names = [...new Set([...leftLabs.keys(), ...rightLabs.keys()])].sort(codePointCompare);
    const items = names.map(name => {
      const leftMatches = leftLabs.get(name) ?? [], rightMatches = rightLabs.get(name) ?? [];
      const leftBlocks = leftMatches.flatMap(match => match.blocks), rightBlocks = rightMatches.flatMap(match => match.blocks);
      let leftValue = leftMatches[0]?.value ?? null, rightValue = rightMatches[0]?.value ?? null;
      let reason: Reason | null = null;
      if (leftMatches.length > 1 || rightMatches.length > 1) reason = "ambiguous_match";
      else if (!objectValue(leftValue) || !objectValue(rightValue)) reason = "not_recorded_in_selection";
      else if (!typedJsonEqual(get(leftValue, "unit"), get(rightValue, "unit"))) reason = "incompatible_units";
      else if ([leftValue, rightValue].some(value => value.value == null && value.value_text == null)) reason = "not_recorded_in_selection";
      else if (!typedJsonEqual(get(leftValue, "analyte"), get(rightValue, "analyte"))) reason = "identity_not_established";
      if (objectValue(leftValue)) leftValue = withoutId(leftValue);
      if (objectValue(rightValue)) rightValue = withoutId(rightValue);
      return item(name, leftBlocks, rightBlocks, leftValue, rightValue, reason);
    });
    return { method: "literal_fields_v1", items: items.length ? items : [item("Selected tests", left.blocks, right.blocks)] };
  }

  const leftFields = fields(left), rightFields = fields(right);
  const paths = [...new Set([...leftFields.keys(), ...rightFields.keys()])].sort(codePointCompare);
  const items = paths.flatMap(path => {
    const name = path.replace(/^\/+/, "").split("/")[0];
    if (OMIT.has(name)) return [];
    const leftBlocks = leftFields.get(path) ?? [], rightBlocks = rightFields.get(path) ?? [];
    const leftValue = selectedValue(left, path, leftBlocks), rightValue = selectedValue(right, path, rightBlocks);
    let reason: Reason | null = null;
    if (name === "dose" && !typedJsonEqual(get(left.canonical, "dose_unit"), get(right.canonical, "dose_unit"))) reason = "incompatible_units";
    if (name === "details" && objectValue(leftValue) && objectValue(rightValue)) {
      const keys = new Set([...Object.keys(leftValue), ...Object.keys(rightValue)]);
      if ([...keys].some(key => key.endsWith("unit") && !typedJsonEqual(get(leftValue, key), get(rightValue, key)))) reason = "incompatible_units";
    }
    const words = name.replace(/_/g, " ");
    const label = words.slice(0, 1).toUpperCase() + words.slice(1).toLowerCase();
    return [item(label, leftBlocks, rightBlocks, leftValue, rightValue, reason, ["body", "notes"].includes(name))];
  });
  return { method: "literal_fields_v1", items: items.length ? items : [item("Selected fields", left.blocks, right.blocks)] };
}

export function recordComparisonMatches(sources: Source[], comparison: Comparison): boolean {
  try {
    return typedJsonEqual(buildRecordComparison(sources), comparison);
  } catch {
    return false;
  }
}
