import type { LabResult, ResultFlag } from "./types";

export const FLAG_LABEL: Record<ResultFlag, string> = {
  normal: "Normal",
  low: "Low",
  high: "High",
  critical_low: "Critical low",
  critical_high: "Critical high",
  abnormal: "Abnormal",
  indeterminate: "—",
};

/** Maps a result flag to a Badge variant for at-a-glance abnormality. */
export function flagVariant(flag: ResultFlag): "success" | "warning" | "destructive" | "outline" {
  if (flag === "normal") return "success";
  if (flag === "low" || flag === "high" || flag === "abnormal") return "warning";
  if (flag === "critical_low" || flag === "critical_high") return "destructive";
  return "outline";
}

export function isAbnormal(flag: ResultFlag): boolean {
  return flag !== "normal" && flag !== "indeterminate";
}

export const isCritical = (f: ResultFlag): boolean =>
  f === "critical_low" || f === "critical_high";

/** Human reference range, e.g. "3.9–5.5", "≤ 5.0", "≥ 1.0", or free text. */
export function referenceText(
  r: Pick<LabResult, "analyte" | "unit" | "ref_low" | "ref_high" | "ref_text">,
  locale?: string,
): string {
  if (r.ref_text) return r.ref_text;
  const format = (v: number) => formatLabValue(r.analyte, v, r.unit, locale);
  if (r.ref_low != null && r.ref_high != null) return `${format(r.ref_low)}–${format(r.ref_high)}`;
  if (r.ref_high != null) return `≤ ${format(r.ref_high)}`;
  if (r.ref_low != null) return `≥ ${format(r.ref_low)}`;
  return "—";
}

export function resultValue(
  r: Pick<LabResult, "analyte" | "value" | "value_text" | "unit">,
  locale?: string,
): string {
  const v = formatLabValue(r.analyte, r.value ?? r.value_text, r.unit, locale);
  return r.unit ? `${v} ${r.unit}` : v;
}

/** A custom analyte has no catalog entry, so its key IS its label — but a raw slug
 *  (`hep_c_ab`) must never reach the screen, a chart selector, or an accessible name. */
export const humanizeAnalyte = (key: string): string =>
  key.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

// ── Flag preview ─────────────────────────────────────────────────────────────────────────────
//
// Mirrors `app/services/lab.py` (`auto_flag` / `compute_qualitative_flag`) so the chip shown
// WHILE TYPING matches the flag the server will store. That is the only client-side use: a
// STORED flag is never re-derived here. The server resolves it on read — the value against the
// result's OWN range, unless the person recorded the report's flag — and every surface (web,
// Android, iOS, and the offline archive viewer, whose archive is written with the resolved
// value) renders exactly what it is given. A second definition on the client could only disagree.

/** Tokens a qualitative reference uses to mean "nothing found". Keep byte-identical to the
 *  backend's `_QUALITATIVE_NEGATIVE`. */
const QUALITATIVE_NEGATIVE = new Set([
  "negative",
  "non reactive",
  "nonreactive",
  "not reactive",
  "not detected",
  "none detected",
  "no growth",
  "absent",
  "nil",
  "none",
  "normal",
]);

const normQualitative = (s: string) =>
  s
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();

/** After normalisation "<0.5" reads "0 5" — a numeric pair belongs in value/ref_low/ref_high. */
const NUMERIC_RE = /^\d+( \d+)*$/;

/** Flag a text result against a text reference. A REACTIVE serology against "Non-reactive" is
 *  the most important result a panel can carry and has no numeric value at all, so it must
 *  never fall through to `normal`; anything not safely decidable is `indeterminate`. */
export function computeQualitativeFlag(
  valueText: string | null | undefined,
  refText: string | null | undefined,
): ResultFlag {
  if (!valueText || !refText) return "indeterminate";
  const v = normQualitative(valueText);
  const r = normQualitative(refText);
  if (!v || !r) return "indeterminate";
  if (NUMERIC_RE.test(v) || NUMERIC_RE.test(r)) return "indeterminate";
  if (v === r) return "normal";
  if (QUALITATIVE_NEGATIVE.has(r)) return QUALITATIVE_NEGATIVE.has(v) ? "normal" : "abnormal";
  return "indeterminate";
}

/** The flag a result carries when the person hasn't recorded the report's own flag: the value
 *  against the result's OWN range only. Never critical — "critical" comes only from the report.
 * No range and no report flag ⇒ `indeterminate`; a false `normal` is
 *  the one outcome that must not happen.
 *  TWIN: Python app/services/lab.py `auto_flag` ↔ Android ui/LabsScreen.kt `autoFlag` ↔ iOS
 *  Screens/LabsScreen.swift `autoFlag`; vectors `row_flag` in tests/fixtures/lab_reference_ranges_v1.json. */
export function autoFlag(
  value: number | null | undefined,
  refLow: number | null | undefined,
  refHigh: number | null | undefined,
  valueText?: string | null,
  refText?: string | null,
): ResultFlag {
  if (value == null) return computeQualitativeFlag(valueText, refText);
  if (refLow == null && refHigh == null) return "indeterminate";
  if (refLow != null && value < refLow) return "low";
  if (refHigh != null && value > refHigh) return "high";
  return "normal";
}

/** The flag a row shows while it is edited: the report's own flag when the person recorded one,
 *  else the range comparison. TWIN: Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift
 *  `rowFlag`; vectors `row_flag` in tests/fixtures/lab_reference_ranges_v1.json. */
export function rowFlag(
  reportFlag: ResultFlag | null | undefined,
  value: number | null | undefined,
  refLow: number | null | undefined,
  refHigh: number | null | undefined,
  valueText?: string | null,
  refText?: string | null,
): ResultFlag {
  return reportFlag ?? autoFlag(value, refLow, refHigh, valueText, refText);
}

// ── Reference range sources and the report's flag ────────────────────────────────────────────
//
// TWIN: web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift; every
// string is byte-identical to the `copy` block of tests/fixtures/lab_reference_ranges_v1.json.

/** Where a lab result's range came from: read from the report, typed by the person, or our
 *  catalogue suggestion accepted unchanged. `null` = no range, or unknown (never guessed). */
export type RefSource = "report" | "user" | "suggested";

export const SUGGESTED_SUFFIX = " (suggested)";
export const REPORT_FLAG_LABEL = "Flag on the report";
export const REPORT_FLAG_NOT_MARKED = "Not marked";
/** The flags a person can record from the report, in order, after a leading "Not marked". */
export const REPORT_FLAG_OPTIONS: readonly ResultFlag[] = ["low", "high", "critical_low", "critical_high", "abnormal"];
/** On a review row whose range or flag the parser couldn't read, until the person edits either. */
export const RANGE_UNREAD_NOTE = "We couldn't read this line in full. Check the value, unit, range and flag against the report.";
/** Kept beside every verdict sentence: the band is the top of the page and a reader may never
 *  scroll to the disclaimer. */
export const RANGE_CAVEAT =
  "Flags compare each value with the reference range recorded for that result. They are not a diagnosis.";
/** Under an empty collection date: a report's date we don't know is never filled with today. */
export const COLLECTION_DATE_NEEDED = "Add the date these results were collected.";

export const LAB_DIALOG_INTRO =
  "Pick a panel to pre-fill analytes and units with suggested reference ranges. Change each range to match the report.";
/** The `MedicalDisclaimer` under every lab panel list (Labs page, person-page card). */
export const LAB_DISCLAIMER =
  "Flags compare each value with the reference range recorded for that result, or repeat the flag the report gives. They are not a diagnosis, and your clinician's reading takes precedence.";

/** Appended to a result's range text wherever it is shown: only our suggestion is labelled. */
export function refSourceSuffix(source: RefSource | null | undefined): string {
  return source === "suggested" ? SUGGESTED_SUFFIX : "";
}

/** The source of a review row seeded from a parsed report: a printed bound wins (`report`);
 *  a range filled only from the catalogue is `suggested`; nothing filled is `null`. */
export function seedRefSource(
  printedLow: number | null,
  printedHigh: number | null,
  filledLow: number | null,
  filledHigh: number | null,
): RefSource | null {
  if (printedLow != null || printedHigh != null) return "report";
  if (filledLow != null || filledHigh != null) return "suggested";
  return null;
}

/** The range a review row seeded from a parsed report opens with. The report's printed bounds win
 *  WHOLE: if either side was printed, the other stays empty (a printed "< 41" never borrows the
 *  catalogue's 7 as its low). Only when nothing was printed does the catalogue range fill both
 *  sides, as `suggested`. `catalogLow`/`catalogHigh` are already converted into the report's unit
 *  by the caller (null when they cannot be). Vectors: `seed_range` in the fixture. */
export function seedRange(
  printedLow: number | null,
  printedHigh: number | null,
  catalogLow: number | null,
  catalogHigh: number | null,
): { low: number | null; high: number | null; source: RefSource | null } {
  const printed = printedLow != null || printedHigh != null;
  const low = printed ? printedLow : catalogLow;
  const high = printed ? printedHigh : catalogHigh;
  return { low, high, source: seedRefSource(printedLow, printedHigh, low, high) };
}

/** A catalogue range stated in `unit`, converted only the way `convertLabValue` converts; null
 *  when it cannot be stated there, when `unit` is blank, or when the catalogue has no range. A
 *  suggestion holds only in a unit it can be stated in: a row whose range is still `suggested`
 *  re-derives it through this on every unit change and blanks its bounds on null (the row stays
 *  `suggested`, sent as no range, so restoring the unit restores it), so a value is never judged
 *  against our range in another unit.
 *  TWIN: Android `ui/LabsScreen.kt` ↔ iOS `Screens/LabsScreen.swift` `suggestedRangeIn`; vectors
 *  `suggested_range_in` in tests/fixtures/lab_reference_ranges_v1.json. */
export function suggestedRangeIn(
  analyte: string,
  catalogLow: number | null | undefined,
  catalogHigh: number | null | undefined,
  catalogUnit: string | null | undefined,
  unit: string | null | undefined,
): { low: number | null; high: number | null } | null {
  if (!normaliseLabUnit(unit)) return null;
  const into = (v: number | null | undefined) =>
    v != null ? convertLabValue(analyte, v, catalogUnit ?? null, unit ?? null) : null;
  const low = into(catalogLow);
  const high = into(catalogHigh);
  return low == null && high == null ? null : { low, high };
}

/** Onboarding's one-result step says which suggested range saving will accept. */
export function onboardingRangeNote(band: string, unit: string | null): string {
  return `Suggested range ${band}${unit ? ` ${unit}` : ""}. Saving accepts it; you can change it later in Labs.`;
}

// ── Unit conversion ──────────────────────────────────────────────────────────────────────────
//
// TWIN: Python app/services/lab_units.py ↔ web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt
// ↔ iOS Screens/LabsScreen.swift. Keep aliases and the eleven copied factors in sync.
//
// Twin of `web/src/lib/units.ts convertMetricValue` in spirit: a trend chart must never plot two
// units on one axis. HbA1c recorded as 6.2 % then 42 mmol/mol used to draw a steeply RISING line
// on an axis labelled "%", when 42 mmol/mol IS 6.0 % — an improvement rendered as a sixfold rise.
//
// Only conversions that actually occur between real lab report conventions are listed. An
// unknown unit is NEVER coerced — the point is excluded and the exclusion is stated.

type Conv = { to: (v: number) => number; from: (v: number) => number };

/** analyte -> canonical unit -> { other unit -> conversion into canonical }. */
const LAB_UNIT_CONVERSIONS: Record<string, { canonical: string; from: Record<string, Conv> }> = {
  // IFCC (mmol/mol) <-> DCCT/NGSP (%)
  hba1c: {
    canonical: "%",
    from: {
      "mmol/mol": { to: (v) => v / 10.929 + 2.15, from: (v) => (v - 2.15) * 10.929 },
    },
  },
  // Lipids: mg/dL -> mmol/L
  total_cholesterol: { canonical: "mmol/L", from: { "mg/dl": mgdl(38.67) } },
  ldl: { canonical: "mmol/L", from: { "mg/dl": mgdl(38.67) } },
  hdl: { canonical: "mmol/L", from: { "mg/dl": mgdl(38.67) } },
  triglycerides: { canonical: "mmol/L", from: { "mg/dl": mgdl(88.57) } },
  glucose_fasting: { canonical: "mmol/L", from: { "mg/dl": mgdl(18.016) } },
  glucose_random: { canonical: "mmol/L", from: { "mg/dl": mgdl(18.016) } },
  creatinine: { canonical: "µmol/L", from: { "mg/dl": mgdl(1 / 88.4) } },
  bilirubin: { canonical: "µmol/L", from: { "mg/dl": mgdl(1 / 17.1) } },
  calcium: { canonical: "mmol/L", from: { "mg/dl": mgdl(4.0) } },
  hemoglobin: { canonical: "g/L", from: { "g/dl": mgdl(0.1) } },
};

// Custom analyte/unit tokens must never resolve inherited Object.prototype keys.
Object.setPrototypeOf(LAB_UNIT_CONVERSIONS, null);
for (const table of Object.values(LAB_UNIT_CONVERSIONS)) Object.setPrototypeOf(table.from, null);

/** `divisor` converts the non-canonical unit INTO the canonical one by division. */
function mgdl(divisor: number): Conv {
  return { to: (v) => v / divisor, from: (v) => v * divisor };
}

/** Lookup only: Unicode whitespace and recognised micro prefixes, never dimensions or U/L. */
export function normaliseLabUnit(unit: string | null | undefined): string {
  return (unit ?? "").toLowerCase()
    .replace(/[\s\u0085\u001c-\u001f]/gu, "")
    .replace(/μ/g, "µ")
    .replace(/(^|\/)u(?=(?:mol|g|iu|l)(?:$|[/·^]))/g, "$1µ");
}

/** The unit an analyte's trend should be plotted in — the catalog's canonical unit when we
 *  know how to convert into it, else whichever unit the series already agrees on. */
export function canonicalUnit(analyte: string, units: (string | null)[]): string | null {
  const table = LAB_UNIT_CONVERSIONS[analyte];
  if (table) return table.canonical;
  const present = [...new Set(units.map(normaliseLabUnit).filter(Boolean))];
  return present.length === 1 ? (units.find((u) => normaliseLabUnit(u) === present[0]) ?? null) : null;
}

export interface ConvertedPoint<T> {
  point: T;
  value: number;
  converted: boolean;
}

/** TWIN: Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift.
 *  Order by date, plain-text panel ID, then input analyte position (sort a copy).
 *  Without a conversion table the newest numeric unit wins;
 *  even a unitless axis must exclude points carrying another unit. */
export function labTrendSeries<T extends { collected_on: string; panel_id: string; value: number | null; unit?: string | null }>(
  analyte: string,
  series: T[],
): { unit: string | null; newest: T | null; points: ConvertedPoint<T>[]; converted: number; excluded: number } {
  const numeric = series.map((point, index) => ({ point, index }))
    .filter(({ point }) => point.value != null)
    .sort((a, b) => {
      if (a.point.collected_on !== b.point.collected_on) return a.point.collected_on < b.point.collected_on ? -1 : 1;
      if (a.point.panel_id !== b.point.panel_id) return a.point.panel_id < b.point.panel_id ? -1 : 1;
      return a.index - b.index;
    }).map(({ point }) => point);
  const newest = numeric[numeric.length - 1] ?? null;
  const newestUnit = newest?.unit ?? null;
  const unit = canonicalUnit(analyte, []) ?? (normaliseLabUnit(newestUnit) ? newestUnit : null);
  const points: ConvertedPoint<T>[] = [];
  let excluded = 0;
  for (const point of numeric) {
    const value = !normaliseLabUnit(unit) && normaliseLabUnit(point.unit)
      ? null : convertLabValue(analyte, point.value as number, point.unit ?? null, unit);
    if (value == null) { excluded++; continue; }
    points.push({ point, value, converted: value !== point.value });
  }
  return { unit, newest, points, converted: points.filter((p) => p.converted).length, excluded };
}

/** Convert one value into `target`. `null` = we don't know how, so the caller must EXCLUDE the
 *  point rather than plot a number in the wrong unit. */
export function convertLabValue(
  analyte: string,
  value: number,
  from: string | null,
  target: string | null,
): number | null {
  const f = normaliseLabUnit(from);
  const t = normaliseLabUnit(target);
  if (!t || f === t) return value;
  if (!f) return null; // unit-less point in a united series — can't vouch for it
  const table = LAB_UNIT_CONVERSIONS[analyte];
  if (!table || normaliseLabUnit(table.canonical) !== t) return null;
  const conv = Object.entries(table.from).find(([unit]) => normaliseLabUnit(unit) === f)?.[1];
  return conv ? conv.to(value) : null;
}

// TWIN: Python app/services/lab_units.py (conversion only) ↔ web/src/lib/labs.ts
// ↔ Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift. The backend never rounds.
/** Presentation only: table analytes in recognised units have fixed display policies.
 *  Everything else retains up to ten decimal places, clearing only binary noise. */
export function formatLabValue(
  analyte: string,
  value: number | string | null | undefined,
  unit: string | null | undefined,
  locale?: string,
): string {
  if (typeof value === "string") return value;
  if (value == null || !Number.isFinite(value)) return "—";
  const token = normaliseLabUnit(unit);
  const table = LAB_UNIT_CONVERSIONS[analyte];
  const recognised = table && (normaliseLabUnit(table.canonical) === token
    || Object.keys(table.from).some((key) => normaliseLabUnit(key) === token));
  const fixed = recognised && analyte === "hba1c";
  const decimals = fixed ? (token === "%" ? 1 : 0) : recognised ? 2 : 10;
  const options: Intl.NumberFormatOptions = {
    useGrouping: false,
    minimumFractionDigits: fixed ? decimals : 0,
    maximumFractionDigits: decimals,
  };
  let formatter: Intl.NumberFormat;
  try {
    formatter = new Intl.NumberFormat(locale, options);
  } catch {
    formatter = new Intl.NumberFormat("en-GB", options);
  }
  const text = formatter.format(value);
  // Intl preserves a negative sign even when the rounded magnitude is zero.
  return text === formatter.format(-0) ? formatter.format(0) : text;
}

/** TWIN: Python app/services/lab_units.py (conversion only) ↔ web/src/lib/labs.ts
 *  ↔ Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift (client note copy). */
export function unitNote(converted: number, excluded: number, unit: string | null): string | null {
  if (converted === 0 && excluded === 0) return null;
  const parts: string[] = [];
  if (converted > 0)
    parts.push(`${converted} result${converted === 1 ? "" : "s"} converted to ${unit ?? ""}`);
  if (excluded > 0)
    parts.push(
      `${excluded} result${excluded === 1 ? "" : "s"} in another unit ${excluded === 1 ? "is" : "are"} not shown`,
    );
  return parts.join(" · ") + ".";
}

// ── Each result with its own range on the trend ──────────────────────────────────────────────
//
// A trend used to
// shade the NEWEST result's range across every result, so one lab's range judged another lab's
// results. Now a shared band is drawn only when every plotted result carries the same range;
// otherwise each result is drawn with its own.
// TWIN: web/src/lib/labs.ts ↔ Android ui/LabsScreen.kt ↔ iOS Screens/LabsScreen.swift
// (`LabPointRange`, `labTrendPointRanges`, `labTrendRanges` and the copy below); vectors
// `trend_ranges` and strings `copy` in tests/fixtures/lab_reference_ranges_v1.json.

export const RANGES_DIFFER_NOTE =
  "These results have different reference ranges, so each one is shown with its own.";
/** Appended to the chart's text alternative whenever a per-result range is drawn, and shown as
 *  the visible caption when per-result ranges do not differ (no other note explains them). */
export const PER_POINT_RANGES_SPOKEN = "Each result is shown with its own reference range.";
export const REFERENCE_BAND_LABEL = "reference range";
/** A shared band built from our suggestion is never captioned as the report's range. */
export const SUGGESTED_BAND_LABEL = "suggested range";
export const SOME_SUGGESTED_NOTE = "These include suggested ranges, which were not printed on a report.";

/** One plotted result's range in the axis unit. `suggested` = the result's `ref_source` is
 *  `"suggested"`; a missing source (an older result) is not. */
export type LabPointRange = { low: number | null; high: number | null; suggested: boolean };

/** What a trend draws: one `band` when every plotted result shares one two-sided range, else
 *  `perPoint` (each result's own bounds, or null for a result without a range, in plot order).
 *  `differ` = two plotted results disagree; `suggested` = a result with a range is suggested. */
export type LabTrendRanges = {
  band: { low: number; high: number } | null;
  perPoint: ({ low: number | null; high: number | null } | null)[] | null;
  differ: boolean;
  suggested: boolean;
};

/** Each PLOTTED point's own range, converted into the plot unit exactly like its value. A bound
 *  that cannot be converted — or one carrying a unit on a unitless axis — is null, so it draws
 *  nothing rather than a range in the wrong unit. */
export function labTrendPointRanges<
  T extends { unit?: string | null; ref_low?: number | null; ref_high?: number | null; ref_source?: RefSource | null },
>(analyte: string, plot: { unit: string | null; points: ConvertedPoint<T>[] }): LabPointRange[] {
  const axisless = !normaliseLabUnit(plot.unit);
  return plot.points.map(({ point }) => {
    const bound = (v: number | null | undefined) =>
      v == null || (axisless && normaliseLabUnit(point.unit))
        ? null
        : convertLabValue(analyte, v, point.unit ?? null, plot.unit);
    return { low: bound(point.ref_low), high: bound(point.ref_high), suggested: point.ref_source === "suggested" };
  });
}

/** Conversion noise is not a different range. */
function sameBound(a: number | null, b: number | null): boolean {
  if (a == null || b == null) return a == null && b == null;
  return Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(a), Math.abs(b));
}

const hasBound = (r: LabPointRange) => r.low != null || r.high != null;

/** A range's identity is (low, high, suggested): a suggested range is never "the same" as a
 *  printed or typed one, even with the same numbers. A point without a range has no source. */
function sameRange(a: LabPointRange, b: LabPointRange): boolean {
  return sameBound(a.low, b.low) && sameBound(a.high, b.high)
    && (hasBound(a) && a.suggested) === (hasBound(b) && b.suggested);
}

export function labTrendRanges(ranges: LabPointRange[]): LabTrendRanges {
  if (!ranges.some(hasBound)) return { band: null, perPoint: null, differ: false, suggested: false };
  const suggested = ranges.some((r) => hasBound(r) && r.suggested);
  const first = ranges[0];
  const differ = ranges.some((r) => !sameRange(r, first));
  if (!differ && first.low != null && first.high != null) {
    return { band: { low: first.low, high: first.high }, perPoint: null, differ, suggested };
  }
  return { band: null, perPoint: ranges.map((r) => (hasBound(r) ? { low: r.low, high: r.high } : null)), differ, suggested };
}

// Coarse provenance labels for an ObservationSource. Lives here for historical reasons and is
// reused well beyond labs (measurements, sleep) — keep it exported.
export const SOURCE_LABEL: Record<string, string> = {
  manual: "Manual",
  home_test: "Home test",
  device: "Device",
  lab_import: "Lab",
  health_app: "Health app",
  voice: "Voice",
  // Logged through an AI assistant connector (app/mcp_patient). Copy twin: Android/iOS "Assistant".
  assistant: "Assistant",
};
