import type { ImportIssue, ImportPreview, ImportSeriesSummary } from "./types";

// Twins: Android ui/ImportPreview.kt ↔ iOS UI/ImportPreview.swift.
// Presentation only: preserve the server's counts and units, never pair independent extrema.
const num = (n: number) => Number.isInteger(n) ? String(n) : n.toFixed(1);
const range = (low: number, high: number) => low === high ? num(low) : `${num(low)}–${num(high)}`;

function hasSecondary(s: ImportSeriesSummary): boolean {
  return s.value2_count != null && s.value2_count > 0 && s.value2_count <= s.count &&
    s.min_value2 != null && s.max_value2 != null;
}

function singlePair(s: ImportSeriesSummary): boolean {
  return s.metric_type === "blood_pressure" && s.count === 1 && s.value2_count === 1 &&
    hasSecondary(s) && s.min_value === s.max_value && s.min_value2 === s.max_value2;
}

export function importSeriesText(s: ImportSeriesSummary): string {
  const unit = s.unit ? ` ${s.unit}` : "";
  const primary = range(s.min_value, s.max_value) + unit;
  if (s.metric_type !== "blood_pressure") return primary;
  if (singlePair(s)) return `${num(s.min_value)}/${num(s.min_value2!)}${unit}`;
  let text = `Systolic ${primary} · Diastolic `;
  if (!hasSecondary(s)) return text + "unavailable";
  text += range(s.min_value2!, s.max_value2!) + unit;
  if (s.value2_count! < s.count) text += ` · ${s.value2_count} of ${s.count} readings have both values`;
  return text;
}

const actions: Record<ImportIssue["code"], string> = {
  not_number: "Replace this with a number and import the file again.",
  missing_value: "Fill in the missing value and import the file again.",
  invalid_date: "Use a date such as 2026-10-16 and import the file again.",
  invalid_bp: "Use two numbers separated by / and import the file again.",
  unsupported_row: "Check this row against the selected format and import the file again.",
  unreadable_file: "Choose the matching export format and try again.",
};

export function importIssueAction(code: string): string {
  return Object.prototype.hasOwnProperty.call(actions, code) ? actions[code as ImportIssue["code"]] : actions.unreadable_file;
}

const genericMessage = "We couldn't read this file. Check its format and try again.";
const genericIssue = (): ImportIssue =>
  ({ row: null, column: null, code: "unreadable_file", value: null, message: genericMessage });

function canonicalIssue(raw: unknown): ImportIssue | null {
  if (!raw || typeof raw !== "object") return null;
  const i = raw as ImportIssue;
  if (typeof i.code !== "string" || !Object.prototype.hasOwnProperty.call(actions, i.code) ||
    (i.row != null && (!Number.isInteger(i.row) || i.row < 1 || i.row > 2147483647)) ||
    (i.column != null && !["Value", "Blood pressure", "Date/time", "Metric"].includes(i.column)) ||
    (i.value != null && (typeof i.value !== "string" || !/^[A-Za-z0-9.+-]{1,80}$/.test(i.value) ||
      /[\r\n]/.test(i.value))) ||
    (["invalid_date", "invalid_bp", "unreadable_file"].includes(i.code) && i.value != null) ||
    (i.code === "unreadable_file" && i.row != null)) return null;
  const reasons = {
    not_number: i.value ? `'${i.value}' isn't a number.` : "enter a number.",
    missing_value: "a required value is missing.",
    invalid_date: "the date could not be read.",
    invalid_bp: "enter blood pressure as two numbers, such as 128/82.",
    unsupported_row: "this row could not be read.",
    unreadable_file: genericMessage,
  };
  const message = (i.row == null ? "" : `Row ${i.row}: `) + reasons[i.code];
  // A malformed server message is never a display string, even beside otherwise valid fields.
  if (i.message !== message) return null;
  return { row: i.row ?? null, column: i.column ?? null, code: i.code, value: i.value ?? null, message };
}

const warningTemplates = [
  "only the first {} new readings will be imported ({} more are ready for a second import)",
  "{} reading(s) are already in this person's history",
  "refused {} implausible reading(s)",
  "only the first {} readings were imported",
  "skipped {} reading(s) already imported",
  "left out {} reading(s) from a time when stored readings can't be read",
];
const warningPatterns = warningTemplates.map((template) =>
  // nosemgrep: detect-non-literal-regexp -- templates are fixed strings and are regex-escaped
  new RegExp("^" + template.split("{}").map((s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
    .join("([1-9][0-9]{0,4})") + "$"));

function safeWarning(raw: unknown): string | null {
  if (typeof raw !== "string" || raw.length > 240) return null;
  for (const fixed of [
    "stopped after 20000 readings (very large export)",
    "Additional input was not counted; split the file to import the rest.",
  ]) if (raw === fixed) return fixed;
  for (let index = 0; index < warningTemplates.length; index++) {
    const match = warningPatterns[index].exec(raw);
    if (!match || match[0] !== raw) continue;
    const quantities = match.slice(1).map(Number);
    if (quantities.some((n) => n > 20000)) return null;
    let n = 0;
    return warningTemplates[index].replace(/\{\}/g, () => String(quantities[n++]));
  }
  return null;
}

const legacyMessages = (p: ImportPreview): unknown[] => [...(p.warnings ?? []), ...(p.errors ?? [])];

export function importPreviewWarnings(p: ImportPreview): string[] {
  return [...new Set(legacyMessages(p).map(safeWarning).filter((s): s is string => s !== null))];
}

export function importPreviewIssues(p: ImportPreview): ImportIssue[] {
  if (p.issues != null) {
    if (!Array.isArray(p.issues) || p.issues.length > 25) return [genericIssue()];
    const issues = p.issues.map(canonicalIssue);
    return issues.every((i): i is ImportIssue => i !== null) ? issues : [genericIssue()];
  }
  return legacyMessages(p).some((s) => typeof s === "string" && s.length > 0 && safeWarning(s) === null)
    ? [genericIssue()] : [];
}
