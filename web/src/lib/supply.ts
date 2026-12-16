// Medication supply copy twin.
// Twins: Android ui/Supply.kt ↔ iOS UI/Supply.swift — same names in camelCase, and ALL THREE suites
// read the one fixture tests/fixtures/medication_supply_v1.json for every string and vector. The
// server computes every quantity, status and date (app/services/supply.py); clients only FORMAT.
// The offline viewer imports this file by source, so it stays pure: no React, no network, no live
// clock, no device-locale formatting.
//
// Rules the twins must mirror exactly:
//  - formatQuantity: round half-up the DOUBLE x*100 to an integer n (JS Math.round: floor(v + 0.5));
//    render n as integer part, ".", two digits; trim trailing zeros, then a bare ".". Never
//    Double.toString / description / a formatter, and never a locale: the separator is always ".".
//    (1.005 -> "1" because the double x*100 is 100.4999…; 2.675 -> "2.68"; 99999.995 -> "100000".)
//  - runningLow: the id tie-break is an ORDINAL comparison (UTF-16 code units: "B" sorts before "a"),
//    never a locale collation.
import type { Schemas } from "@/lib/schema";
import { parseNumber } from "@/lib/utils";

export type SupplyUnit = Schemas["SupplyIn"]["unit"];
export type StockKind = Schemas["StockEventOut"]["kind"];
export type SupplyKind = "supply_low" | "supply_out";

/** The slice of `SupplyOut` the card line reads. */
export interface SupplyLineInput {
  status: Schemas["SupplyOut"]["status"] | string;
  on_hand: number | null;
  unit: string;
  as_needed: boolean;
  days_left: number | null;
  beyond_horizon: boolean;
}

/** The supply editor's fields as typed (strings, so a half-typed number can be refused). */
export interface SupplyFormFields {
  on_hand: string;
  per_dose: string;
  pack_size: string;
  warn_days: string;
  warn_left: string;
}

/** Unit ids in picker order. */
export const SUPPLY_UNITS: readonly SupplyUnit[] = [
  "tablet",
  "capsule",
  "softgel",
  "gummy",
  "ml",
  "drop",
  "puff",
  "patch",
  "injection",
  "sachet",
  "scoop",
  "dose",
];

/** Singular / plural label per unit ("ml" is invariant). */
const UNIT_LABELS: Record<SupplyUnit, readonly [string, string]> = {
  tablet: ["tablet", "tablets"],
  capsule: ["capsule", "capsules"],
  softgel: ["softgel", "softgels"],
  gummy: ["gummy", "gummies"],
  ml: ["ml", "ml"],
  drop: ["drop", "drops"],
  puff: ["puff", "puffs"],
  patch: ["patch", "patches"],
  injection: ["injection", "injections"],
  sachet: ["sachet", "sachets"],
  scoop: ["scoop", "scoops"],
  dose: ["dose", "doses"],
};

/** Every user-visible string, verbatim from the fixture's `copy`. `{n}` / `{date}` are filled by the caller. */
export const SUPPLY_COPY = {
  section_title: "Track supply",
  switch_label: "Track how much I have",
  settings_hint: "Doses you log for this item count against your supply.",
  field_on_hand: "How many do you have now?",
  field_unit: "Unit",
  field_per_dose: "Each dose uses",
  field_pack_size: "A refill adds",
  field_warn_days: "Warn me {n} days before it runs out",
  field_warn_left: "Warn me when this many or fewer are left",
  action_refill: "Refilled",
  action_count: "Count…",
  action_history: "Supply history",
  refill_title: "Record a refill",
  refill_field: "Amount added",
  refill_button: "Add to supply",
  count_title: "Update your count",
  count_field: "How many do you have now?",
  count_button: "Save count",
  history_title: "Supply history",
  history_note: "A count resets your supply, so entries before it can't change it.",
  history_empty: "No supply changes yet.",
  running_low_heading: "Running low",
  archive_prefix: "At export ({date}): ",
  err_on_hand_required: "Enter how many you have now.",
  err_quantity: "Enter a number from 0 to 100000.",
  err_refill: "Enter an amount more than 0 and up to 100000.",
  err_per_dose: "Each dose must use more than 0 and up to 1000.",
  err_pack_size: "A refill must add more than 0 and up to 100000.",
  err_warn_days: "Use a whole number of days from 0 to 90.",
  err_warn_left: "Enter a number from 0 to 100000.",
  os_title_low: "Supply running low",
  os_title_out: "Supply ran out",
  os_body: "Open DossierMD to see it.",
} as const;

// Card-line pieces that are not in the fixture's `copy` table.
const LINE_SEP = " · ";
const LINE_LOW = "Running low";
const LINE_OUT = "Out of supply · refill or update the count";
const LINE_NEEDS_COUNT = "Supply unknown · count what you have";
const LINE_BEYOND_HORIZON = "enough for over a year";
const LINE_ENOUGH = "enough to finish the course";
const LINE_PAUSED = "paused";
const WARN_ON_RUN_OUT = "Warn me when it runs out";

const FORM_UNITS: Record<string, SupplyUnit> = {
  tablet: "tablet",
  pill: "tablet",
  caplet: "tablet",
  capsule: "capsule",
  softgel: "softgel",
  gummy: "gummy",
  liquid: "ml",
  syrup: "ml",
  solution: "ml",
  suspension: "ml",
  drops: "drop",
  inhaler: "puff",
  spray: "puff",
  patch: "patch",
  injection: "injection",
  pen: "injection",
  powder: "scoop",
  sachet: "sachet",
};

const has = (table: object, key: string) => Object.prototype.hasOwnProperty.call(table, key);

/** The unit a new item's form suggests (case-insensitive on the trimmed form); anything else is `dose`. */
export function defaultSupplyUnit(form: string | null | undefined): SupplyUnit {
  const key = (form ?? "").trim().toLowerCase();
  return has(FORM_UNITS, key) ? FORM_UNITS[key] : "dose";
}

/** At most 2 decimals, half-up, trailing zeros dropped, always ".". */
export function formatQuantity(x: number): string {
  return String(Math.round(x * 100) / 100);
}

/** Singular only when `qty == 1`; an unknown unit reads "dose(s)". */
export function unitLabel(unit: string, qty: number): string {
  const labels = has(UNIT_LABELS, unit) ? UNIT_LABELS[unit as SupplyUnit] : UNIT_LABELS.dose;
  return qty === 1 ? labels[0] : labels[1];
}

const amount = (qty: number, unit: string) => `${formatQuantity(qty)} ${unitLabel(unit, qty)}`;

/**
 * The supply card's one line. `enoughUntil` is the caller's already-formatted date (account
 * formatters); only an `ok` supply that is not as-needed and not beyond the horizon uses it, and
 * `out` is never dated whatever the server sent.
 */
export function supplyLine(s: SupplyLineInput, enoughUntil: string | null): string {
  if (s.status === "needs_count" || s.on_hand === null) return LINE_NEEDS_COUNT;
  if (s.status === "out") return LINE_OUT;
  const left = `${amount(s.on_hand, s.unit)} left`;
  if (s.status === "low") {
    if (s.as_needed || s.days_left === null) return `${LINE_LOW}${LINE_SEP}${left}`;
    if (s.days_left <= 0) return `${LINE_LOW}${LINE_SEP}runs out today`;
    return `${LINE_LOW}${LINE_SEP}about ${s.days_left} ${s.days_left === 1 ? "day" : "days"} left`;
  }
  if (s.status === "enough") return `${left}${LINE_SEP}${LINE_ENOUGH}`;
  if (s.status === "paused") return `${left}${LINE_SEP}${LINE_PAUSED}`;
  if (s.beyond_horizon) return `${left}${LINE_SEP}${LINE_BEYOND_HORIZON}`;
  if (!s.as_needed && enoughUntil) return `${left}${LINE_SEP}enough until ${enoughUntil}`;
  return left;
}

/** The refill / count dialog's description: the item and what is counted, "Metformin · tablets". */
export function stockDialogDescription(name: string, unit: string): string {
  return `${name}${LINE_SEP}${unitLabel(unit, 2)}`;
}

/** A Home "Running low" row: "{name} · {card line}". Only low and out items are listed, and their
 *  lines never carry a date. */
export function runningLowRowLabel(name: string, s: SupplyLineInput): string {
  return `${name}${LINE_SEP}${supplyLine(s, null)}`;
}

/** "Last refilled {date}", else "Counted {date}", else null. Dates arrive preformatted. */
export function supplyHistoryCaption(lastRefill: string | null, counted: string | null): string | null {
  if (lastRefill) return `Last refilled ${lastRefill}`;
  if (counted) return `Counted ${counted}`;
  return null;
}

/** One supply-history row. */
export function stockEventLine(kind: StockKind, quantity: number, unit: string): string {
  const q = amount(quantity, unit);
  switch (kind) {
    case "refill":
      return `Refilled +${q}`;
    case "count":
      return `Counted ${q}`;
    case "dose_size":
      return `Each dose uses ${q}`;
    case "rebase":
      return `Carried over${LINE_SEP}${formatQuantity(quantity)} ${unitLabel(unit, quantity)} on hand`;
  }
}

/** The accessible name of a history row's remove button. */
export function removeStockEventLabel(kind: "refill" | "count", quantity: number, unit: string, date: string): string {
  return `Remove ${kind} of ${amount(quantity, unit)} on ${date}`;
}

/** The in-app alert row title. Never dated: an alert is a standing state, not an event. */
export function supplyAlertTitle(kind: SupplyKind, name: string | null): string {
  const who = (name ?? "").trim() || "A medication";
  return `${who} ${kind === "supply_low" ? "is running low" : "has run out"}`;
}

/** The OS-notification title: names no item and no date, so nothing about the regimen sits on a lock screen. */
export function supplyOsTitle(kind: SupplyKind): string {
  return kind === "supply_low" ? SUPPLY_COPY.os_title_low : SUPPLY_COPY.os_title_out;
}

/** The warn-days field label: 0 reads "Warn me when it runs out". */
export function warnDaysLabel(n: number): string {
  if (n === 0) return WARN_ON_RUN_OUT;
  const days = n === 1 ? "1 day" : `${n} days`;
  return SUPPLY_COPY.field_warn_days.replace("{n} days", days);
}

const MAX_QUANTITY = 100000;
const MAX_PER_DOSE = 1000;
const MAX_WARN_DAYS = 90;

const blank = (raw: string) => raw.trim() === "";

/** A number in [0, max], or null when it is not one. */
function inRange(raw: string, max: number): number | null {
  const n = parseNumber(raw);
  return n !== null && n >= 0 && n <= max ? n : null;
}

/** A number in (0, max], or null. */
function positiveUpTo(raw: string, max: number): number | null {
  const n = parseNumber(raw);
  return n !== null && n > 0 && n <= max ? n : null;
}

/**
 * The first problem in the supply editor, in field order (on hand, per dose, pack size, warn days,
 * warn left), else null. `requireOnHand` is true when the save sends a count (tracking starts or the
 * unit changes). A blank pack size or warn-left is allowed: the server defaults them.
 */
export function supplyFormError(f: SupplyFormFields, requireOnHand: boolean): string | null {
  if (blank(f.on_hand)) {
    if (requireOnHand) return SUPPLY_COPY.err_on_hand_required;
  } else if (inRange(f.on_hand, MAX_QUANTITY) === null) {
    return SUPPLY_COPY.err_quantity;
  }
  if (positiveUpTo(f.per_dose, MAX_PER_DOSE) === null) return SUPPLY_COPY.err_per_dose;
  if (!blank(f.pack_size) && positiveUpTo(f.pack_size, MAX_QUANTITY) === null) return SUPPLY_COPY.err_pack_size;
  const days = blank(f.warn_days) ? null : inRange(f.warn_days, MAX_WARN_DAYS);
  if (days === null || !Number.isInteger(days)) return SUPPLY_COPY.err_warn_days;
  if (!blank(f.warn_left) && inRange(f.warn_left, MAX_QUANTITY) === null) return SUPPLY_COPY.err_warn_left;
  return null;
}

/** The refill / count dialog's amount check. A count may be 0; a refill must add something. */
export function stockQuantityError(kind: "refill" | "count", raw: string): string | null {
  if (kind === "refill") return positiveUpTo(raw, MAX_QUANTITY) === null ? SUPPLY_COPY.err_refill : null;
  return inRange(raw, MAX_QUANTITY) === null ? SUPPLY_COPY.err_quantity : null;
}

/**
 * The "Running low" list: status low or out only; out first, then fewest days left (unknown last),
 * then least on hand (unknown last), then id. Returns a new array.
 */
export function runningLow<
  T extends { id: string; supply?: { status: string; days_left: number | null; on_hand: number | null } | null },
>(items: T[]): T[] {
  const last = (n: number | null | undefined) => (n === null || n === undefined ? Number.POSITIVE_INFINITY : n);
  return items
    .filter((i) => i.supply?.status === "low" || i.supply?.status === "out")
    .sort((a, b) => {
      const sa = a.supply!;
      const sb = b.supply!;
      const out = (sb.status === "out" ? 1 : 0) - (sa.status === "out" ? 1 : 0);
      if (out !== 0) return out;
      const d = last(sa.days_left) - last(sb.days_left);
      if (d !== 0 && !Number.isNaN(d)) return d;
      const h = last(sa.on_hand) - last(sb.on_hand);
      if (h !== 0 && !Number.isNaN(h)) return h;
      return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
    });
}
