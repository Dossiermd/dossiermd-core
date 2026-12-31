import { TYPED_SOURCES } from "./dayTotals";
import { SOURCE_LABEL } from "./labs";
import type {
  CalendarEvent,
  EventStatus,
  EventType,
  Measurement,
  MetricRange,
  MetricType,
  RecurrenceUnit,
} from "./types";
import { metricValueOrNull, metricDefinition } from "./units";
import { classifyRange, type ResolvedRange as ResolvedBand } from "./measurementSummary";
import { formatDate, formatDateTime, today, userMeasurementPrefs, userTempUnit, zonedHhmm } from "./utils";

export const EVENT_TYPES: { value: EventType; label: string }[] = [
  { value: "appointment", label: "Appointment" },
  { value: "test", label: "Test" },
  { value: "screening", label: "Screening" },
  { value: "vaccination", label: "Vaccination" },
  { value: "treatment", label: "Treatment" },
  { value: "review", label: "Review" },
  { value: "medication", label: "Medication" },
  { value: "measurement", label: "Measurement reminder" },
  { value: "class", label: "Fitness class" },
  { value: "other", label: "Other" },
];

/** Metric metadata: label + default unit + whether it takes a second value (BP). */
export const METRICS: {
  value: MetricType;
  label: string;
  unit: string;
  paired?: boolean;
}[] = [
  { value: "weight", label: "Weight", unit: "kg" },
  { value: "height", label: "Height", unit: "cm" },
  { value: "bmi", label: "BMI", unit: "kg/m²" },
  { value: "blood_pressure", label: "Blood pressure", unit: "mmHg", paired: true },
  { value: "heart_rate", label: "Heart rate", unit: "bpm" },
  { value: "blood_glucose", label: "Blood glucose", unit: "mmol/L" },
  { value: "temperature", label: "Temperature", unit: "°C" },
  { value: "oxygen_saturation", label: "Oxygen saturation", unit: "%" },
  { value: "respiratory_rate", label: "Respiratory rate", unit: "/min" },
  { value: "waist", label: "Waist", unit: "cm" },
  { value: "hip", label: "Hip", unit: "cm" },
  { value: "head_circumference", label: "Head circumference", unit: "cm" },
  { value: "peak_flow", label: "Peak flow", unit: "L/min" },
  { value: "inr", label: "INR", unit: "" },
  { value: "steps", label: "Steps", unit: "steps" },
  // Wearable-derived. HRV is split by method (RMSSD vs SDNN) because the two are
  // numerically different — see the MetricType comment in app/models/measurement.py.
  { value: "hrv", label: "HRV (RMSSD)", unit: "ms" },
  { value: "hrv_sdnn", label: "HRV (SDNN)", unit: "ms" },
  { value: "resting_heart_rate", label: "Resting heart rate", unit: "bpm" },
  { value: "vo2max", label: "VO₂ max", unit: "mL/kg/min" },
  { value: "calories_burned", label: "Calories burned", unit: "kcal" },
  { value: "active_calories", label: "Active calories", unit: "kcal" },
  { value: "cigarettes", label: "Cigarettes", unit: "/day" },
  { value: "alcohol_units", label: "Alcohol", unit: "units" },
  { value: "screen_time", label: "Screen time", unit: "min" },
  { value: "other", label: "Other", unit: "" },
];

const METRIC_MAP = Object.fromEntries(METRICS.map((m) => [m.value, m]));
export function metricLabel(t: MetricType): string {
  return METRIC_MAP[t]?.label ?? t;
}
export function metricUnit(t: MetricType): string {
  return metricDefinition(t)?.canonical_unit ?? "";
}
export function metricIsPaired(t: MetricType): boolean {
  return METRIC_MAP[t]?.paired ?? false;
}

// Count/cumulative metrics — steps, plus custom metrics whose name is a daily tally
// (calories burned, active energy/minutes, distance, flights/floors). These read as a
// per-day total (bars), not a line of raw readings with a "normal range". Twin: Android
// `ui/Metrics.kt` isCumulativeMetric ↔ iOS `UI/Metrics.swift` isCumulativeMetric — keep in sync.
//
// "energy" alone is NOT a tally: a self-rated energy level (the check-in card's 0–10 scale,
// logged beside mood and stress) is a continuous score — the condition pack reads
// `other:energy` exactly that way — and summing it into daily-total bars charted "energy 7" for
// a day rated 3 and 4. Only a qualified name is kilocalories: active/total/basal/resting energy,
// or energy burned/expended.
const CUMULATIVE_NAME_RE =
  /\b(calorie|kcal|(?:active|total|basal|resting)[\s_-]*energy|energy[\s_-]*(?:burn|expend)|active\s*min|move|distance|flight|floor|step|water|hydration|fluid)\w*/i;
export function isCumulativeMetric(metric: MetricType, customMetric?: string | null): boolean {
  if (metric === "steps" || metric === "calories_burned" || metric === "active_calories") return true;
  if (metric === "other" && customMetric) return CUMULATIVE_NAME_RE.test(customMetric);
  return false;
}

/**
 * Custom-metric names that are now first-class `MetricType` values. Connectors and importers
 * wrote these as `other:<name>` before the promotion, so a person's history is split across
 * both spellings until an earlier migration relabels the rows. Normalising the SERIES KEY (below)
 * folds them into one chart immediately, so correctness never depends on the migration having
 * run — which also means an un-migrated self-hosted instance behaves correctly.
 *
 * Twin: Android `ui/Metrics.kt PROMOTED_CUSTOM_METRICS` ↔ iOS `Metrics.swift`.
 */
const PROMOTED_CUSTOM_METRICS: Record<string, MetricType> = {
  hrv: "hrv",
  hrv_rmssd: "hrv",
  hrv_sdnn: "hrv_sdnn",
  resting_heart_rate: "resting_heart_rate",
  vo2max: "vo2max",
  vo2_max: "vo2max",
  calories_burned: "calories_burned",
  active_calories: "active_calories",
};

/** The first-class metric a legacy `other:<name>` series now belongs to, or null if it stays
 *  custom. Exported so the promotion is testable and reusable (charts, analytics, readiness). */
export function promotedMetricFor(customMetric?: string | null): MetricType | null {
  if (!customMetric) return null;
  const key = customMetric.trim().toLowerCase();
  // hasOwnProperty.call, not a bare lookup: a series a user legitimately names "Constructor" or
  // "toString" would otherwise return an inherited Object.prototype member, and downstream string
  // work (seriesLabel) would throw and blank the whole page. (hasOwnProperty rather
  // than Object.hasOwn — the TS lib target predates it.)
  return Object.prototype.hasOwnProperty.call(PROMOTED_CUSTOM_METRICS, key)
    ? PROMOTED_CUSTOM_METRICS[key]
    : null;
}

/**
 * A *typical* adult reference range for a metric, for the chart's shaded "normal"
 * band. These are general guidance bands (not personalised clinical thresholds) and
 * unit-aware where it matters (glucose mg/dL vs mmol/L, temperature °C vs °F). For
 * paired BP the band applies to the primary (systolic) line. Returns null when there
 * is no broadly-applicable range (weight, height, steps, …). Mirror of the Android
 * `metricNormalRange` in PersonScreen.kt — keep both in sync.
 */
// TWIN: general reference conversions ↔ app/services/measurement_policy.py; web schedule.ts; Android/iOS Metrics.
export function metricNormalRange(
  metric: MetricType,
  unit?: string | null,
): { low: number; high: number } | null {
  const bands:Partial<Record<MetricType,[number,number]>>={blood_pressure:[90,120],heart_rate:[60,100],oxygen_saturation:[95,100],respiratory_rate:[12,20],bmi:[18.5,24.9],blood_glucose:[3.9,7.8],temperature:[36.1,37.2],inr:[2,3],resting_heart_rate:[50,90]};
  const band=bands[metric], d=metricDefinition(metric);
  if(!band || !d) return null;
  const low=metricValueOrNull(metric,band[0],d.canonical_unit,unit),high=metricValueOrNull(metric,band[1],d.canonical_unit,unit);
  return low===null || high===null ? null : {low,high};
}

export type GoodDirection = "higher" | "lower" | "neutral";

// Custom ("other") metric names whose value is a tally where MORE is better (activity, energy,
// sleep, hydration). Matched case-insensitively on the custom series name.
const HIGHER_BETTER_NAME_RE =
  /\b(step|distance|calorie|kcal|energy|active|move|floor|flight|sleep|water|hydration|fluid|exercise)/i;
const LOWER_BETTER_NAME_RE = /\b(resting|sedentary|stress)/i;

/**
 * Which way is "good" for a metric, so a trend pill can be coloured by SEMANTICS, not just
 * direction — e.g. more steps/calories-burned is good (green when rising), a lower resting heart
 * rate is good (green when falling). Metrics that are context-dependent or judged by a reference
 * band (weight, glucose, temperature…) are "neutral" — coloured blue, never green/amber.
 * Twin: Android `ui/Metrics.kt` `metricGoodDirection` — keep the rules identical.
 */
export function metricGoodDirection(metric: MetricType, customMetric?: string | null): GoodDirection {
  switch (metric) {
    case "steps":
    case "oxygen_saturation":
    case "peak_flow":
    case "hrv": // higher HRV = better autonomic recovery
    case "hrv_sdnn":
    case "vo2max":
    case "calories_burned": // activity tallies — consistent with steps
    case "active_calories":
      return "higher";
    case "resting_heart_rate": // a falling resting HR is the classic fitness adaptation
    case "heart_rate": // resting/typical HR — lower is generally better
    case "blood_pressure":
    case "waist":
    case "hip":
    case "cigarettes": // taper tracking — down is the goal
    case "alcohol_units":
      return "lower";
    case "other":
      if (customMetric && HIGHER_BETTER_NAME_RE.test(customMetric)) return "higher";
      if (customMetric && LOWER_BETTER_NAME_RE.test(customMetric)) return "lower";
      return "neutral";
    default:
      // weight/height/bmi/blood_glucose/temperature/respiratory_rate/inr/… — context-dependent
      // or band-judged elsewhere.
      return "neutral";
  }
}

/** Tone for a trend pill: a move in the good direction → "good"; opposite → "bad"; steady or a
 *  neutral metric → "neutral". Twin: Android `ui/Metrics.kt` `trendTone`. */
export function trendTone(dir: GoodDirection, trend: "up" | "down" | "steady"): "good" | "bad" | "neutral" {
  if (trend === "steady" || dir === "neutral") return "neutral";
  return (trend === "up") === (dir === "higher") ? "good" : "bad";
}

/**
 * A measurement's series identity: a custom ("other") metric gets its own series
 * keyed by its canonical name; standard metrics key by their type. Shared by every
 * surface that groups readings into series (MeasurementsCard, Measurements page).
 */
export function measurementSeriesKey(
  m: Pick<Measurement, "metric_type" | "custom_metric">,
): string {
  if (m.metric_type !== "other" || !m.custom_metric) return m.metric_type;
  // A legacy `other:hrv` reading belongs to the same series as a new first-class `hrv` one.
  return promotedMetricFor(m.custom_metric) ?? `other:${m.custom_metric}`;
}

/**
 * Tokens in a custom metric name that must keep their canonical casing when the name is
 * humanised ("hrv" → "HRV", "spo2" → "SpO2"). Keyed by the UPPERCASED token. Deliberately
 * short and obvious — anything unlisted is simply lower-cased.
 * Twin: Android `ui/Metrics.kt METRIC_ACRONYMS` ↔ iOS `Metrics.swift METRIC_ACRONYMS`.
 */
const METRIC_ACRONYMS: Record<string, string> = {
  HRV: "HRV",
  SDNN: "SDNN",
  RMSSD: "RMSSD",
  BBT: "BBT",
  SPO2: "SpO2",
  BMI: "BMI",
  BMR: "BMR",
  BP: "BP",
  VO2: "VO2",
  VO2MAX: "VO2 max",
  LDL: "LDL",
  HDL: "HDL",
};

/**
 * Human label for a *custom* ("other") metric name. Connectors, importers and the demo
 * seeder write machine keys into `custom_metric` ("resting_heart_rate", "hrv", "hydration")
 * and every surface used to render them verbatim.
 *
 * A name that LOOKS machine-generated — it contains an underscore/hyphen, or it is a single
 * all-lowercase token — is humanised: separators → spaces, whitespace collapsed, sentence
 * case, with the acronyms above kept in their canonical casing. Anything else (a name the
 * user typed: "Morning mood", "BBT", "Orthostatic ΔHR") is returned unchanged, so we never
 * destroy casing someone chose deliberately.
 * Twin: Android `ui/Metrics.kt customMetricLabel` ↔ iOS `Metrics.swift customMetricLabel`.
 */
export function customMetricLabel(name: string): string {
  const raw = name.trim();
  if (!raw) return name;
  const machineish = /[_-]/.test(raw) || (!/\s/.test(raw) && raw === raw.toLowerCase());
  if (!machineish) return raw;
  const words = raw.split(/[\s_-]+/).filter(Boolean);
  if (words.length === 0) return raw;
  const out = words.map((w) => METRIC_ACRONYMS[w.toUpperCase()] ?? w.toLowerCase());
  out[0] = out[0].charAt(0).toUpperCase() + out[0].slice(1);
  return out.join(" ");
}

/** Human label for a series key (handles the `other:<name>` form). */
export function seriesLabel(key: string): string {
  return key.startsWith("other:") ? customMetricLabel(key.slice(6)) : metricLabel(key as MetricType);
}

/** The person's override for a given series (metric + custom name), if one is set. */
export function findRangeOverride(
  overrides: MetricRange[] | undefined,
  metric: MetricType,
  customMetric?: string | null,
): MetricRange | undefined {
  return (overrides ?? []).find(
    (o) =>
      o.metric_type === metric &&
      (metric !== "other" || (o.custom_metric ?? null) === (customMetric ?? null)),
  );
}

/** Whether a metric series is pinned into the person's sparklines (the favourite star).
 *  Twin: Android `isMetricFavorite` in ui/Metrics.kt. */
export function isMetricFavorite(
  overrides: MetricRange[] | undefined,
  metric: MetricType,
  customMetric?: string | null,
): boolean {
  return findRangeOverride(overrides, metric, customMetric)?.favorite ?? false;
}

/**
 * The effective reference band + target for a series: a person's override if set,
 * else the built-in adult default. `isOverride` lets the UI badge a custom range.
 * `low`/`high`/`target` are undefined when neither applies (so the chart hides them).
 */
/**
 * The typical band for a paired metric's SECOND value (blood-pressure diastolic).
 *
 * `metricNormalRange` returns the SYSTOLIC band for blood pressure. Shading that single
 * band across a plot that draws both series put every normal diastolic (~80) below the
 * "typical range". Null for every metric that isn't paired.
 *
 * TWIN: Android `ui/Metrics.kt` metricNormalRange2, iOS `UI/Metrics.swift`.
 */
export function metricNormalRange2(
  metric: MetricType,
  unit?: string | null,
): { low: number; high: number } | null {
  if(metric!=="blood_pressure") return null;
  const low=metricValueOrNull(metric,60,"mmHg",unit),high=metricValueOrNull(metric,80,"mmHg",unit);
  return low===null || high===null ? null : {low,high};
}

/**
 * A DISPLAY-ONLY projection of the server-resolved range delivered with a complete
 * summary (`resolved_range`) into `displayUnit`. It keeps states, sources, label and
 * inclusivity, never reads overrides, metric defaults or condition records, and is null when
 * there is no delivered range or a supplied edge cannot be shown. Resolution
 * (personal → eligible condition → general) happens only on the server.
 *
 * TWIN: Android `ui/Metrics.kt effectiveRange` ↔ iOS `UI/Metrics.swift effectiveRange`.
 */
export function effectiveRange(
  range: ResolvedBand | null | undefined,
  metric: MetricType,
  displayUnit: string | null | undefined,
): ResolvedBand | null {
  if (!range) return null;
  const to = displayUnit ?? range.unit;
  if (metric === "other" || !to || to === range.unit) return range;
  let failed = false;
  const edge = (v: number | null | undefined) => {
    if (v == null) return v ?? null;
    const out = metricValueOrNull(metric, v, range.unit, to);
    if (out === null) failed = true;
    return out;
  };
  const out = { ...range, unit: to, low: edge(range.low), high: edge(range.high), target: edge(range.target),
    value2_low: edge(range.value2_low), value2_high: edge(range.value2_high) };
  return failed ? null : out;
}

/** The numbers a chart may shade: only AVAILABLE edges, never an unavailable or absent one. */
export function drawableBand(range: ResolvedBand | null | undefined): {
  low?: number; high?: number; target?: number; value2Low?: number; value2High?: number;
} {
  if (!range) return {};
  const pick = (v: number | null | undefined, state: string | undefined) => (state === "available" && v != null ? v : undefined);
  return {
    low: pick(range.low, range.states?.low),
    high: pick(range.high, range.states?.high),
    target: pick(range.target, range.states?.target),
    value2Low: pick(range.value2_low, range.states?.value2_low),
    value2High: pick(range.value2_high, range.states?.value2_high),
  };
}

export type { ResolvedBand };
export type BandVerdict = "low" | "normal" | "high" | null;

/**
 * The ONE pure classifier over SERVER-RESOLVED canonical bands, states and inclusivity
 * behind every BP tile/table/recent/person/data/report/widget latest status and every
 * manual/document/voice comparison. High wins a split; an absent BP partner never means Normal;
 * an unavailable or inverted edge gives no verdict. A missing policy gives null (unavailable),
 * never a general fallback. Values must already be in `band.unit`.
 *
 * TWIN: Android `ui/Metrics.kt bpBandStatus` ↔ iOS `UI/Metrics.swift bpBandStatus`;
 * Python authority app/services/measurement_policy.py classify_range.
 */
export function bpBandStatus(
  sys: number,
  dia: number | null | undefined,
  band: ResolvedBand | null | undefined,
): BandVerdict {
  // A blood-pressure verdict is PAIRED: "within" needs both pairs of the person's range (a systolic-only
  // range cannot call 125/100 normal). Twin of Android/iOS `bpBandStatus` (paired = true) and Python
  // `classify_range(..., paired=True)`.
  return band ? classifyRange(sys, dia, band, true) : null;
}

/**
 * Selectable units per metric — the first is the default. Weight and height can
 * each use their own system (e.g. 101 kg + 6 ft); the value is stored in whatever
 * unit was chosen, and BMI normalises across units (see normaliseKg/normaliseCm).
 * Metrics not listed here keep a single free-text unit (the canonical one).
 */
export const UNIT_OPTIONS: Partial<Record<MetricType,string[]>> = Object.fromEntries(
  Object.keys(METRIC_MAP).flatMap(m=>{const d=metricDefinition(m);return d ? [[m,d.allowed_units]] : []}),
);

// The imperial default unit per metric — only where metric vs imperial actually differ.
// Metrics not listed keep their canonical (metric) unit regardless of system. Temperature is
// driven by the user's temperature_unit (°C/°F) setting, so it's intentionally excluded here.
// Twin: Android ui/Metrics.kt IMPERIAL_DEFAULT_UNIT.
export const IMPERIAL_DEFAULT_UNIT: Partial<Record<MetricType, string>> = {
  weight: "lb",
  height: "in",
  waist: "in",
  hip: "in",
  head_circumference: "in",
  // Blood glucose is deliberately NOT here: its unit follows the account COUNTRY (mg/dL vs
  // mmol/L is a regional clinical convention), not the metric/imperial toggle — a UK user who
  // chose imperial must still get mmol/L. See glucoseDefaultUnit.
};

// Countries that report blood glucose in mg/dL. Everyone else uses mmol/L (the SI unit).
const MGDL_COUNTRIES = new Set(["US", "DE", "FR", "IT", "ES", "JP", "IL", "AT", "BE", "PT"]);

/** The blood-glucose unit for an account country — mg/dL in the US and a handful of other
 *  countries, mmol/L everywhere else (and when the country is unknown). Twin: Android/iOS
 *  `glucoseDefaultUnit`. */
export function glucoseDefaultUnit(country: string | null | undefined): "mg/dL" | "mmol/L" {
  return country && MGDL_COUNTRIES.has(country.trim().toUpperCase()) ? "mg/dL" : "mmol/L";
}

/** The unit to pre-fill when logging `metric`, honouring the device's metric/imperial default
 *  preference. (Temperature is handled separately via the °C/°F setting.) */
export function metricDefaultUnit(t: MetricType, system: "metric" | "imperial"): string {
  if (system === "imperial" && IMPERIAL_DEFAULT_UNIT[t]) return IMPERIAL_DEFAULT_UNIT[t] as string;
  return metricUnit(t);
}

/**
 * The ONE unit an account reads a known metric in, wherever a checked value is SHOWN (charts,
 * latest figures, tiles, widgets). Temperature follows the °C/°F setting, blood glucose the
 * account COUNTRY, everything else the metric/imperial system — null system is
 * metric. Null for a custom series, whose own unit is its scale, and for an unknown metric.
 * Values reach this unit through `measurementForDisplay` / `measurementDailyForDisplay`
 * exactly once; computation stays canonical.
 * TWIN: Android ui/Metrics.kt ↔ iOS UI/Metrics.swift `measurementDisplayUnit`; the offline
 * viewer's `displayUnit` (viewer/src/data/series.ts) delegates here. Vectors:
 * tests/fixtures/measurement_display_unit_v1.json.
 */
export function measurementDisplayUnit(
  metric: string,
  system: "metric" | "imperial" | null | undefined,
  country: string | null | undefined,
  temperatureUnit: "c" | "f" | null | undefined,
): string | null {
  if (metric === "other" || !metricDefinition(metric)) return null;
  if (metric === "temperature") return temperatureUnit === "f" ? "°F" : "°C";
  if (metric === "blood_glucose") return glucoseDefaultUnit(country);
  return metricDefaultUnit(metric as MetricType, system === "imperial" ? "imperial" : "metric");
}

/**
 * `measurementDisplayUnit` for the signed-in account: its own /me when the caller holds it,
 * else the preferences AuthProvider installed (`setUserMeasurementPrefs`, `setUserTempUnit`).
 */
export function accountDisplayUnit(
  metric: string,
  user?: { unit_system?: "metric" | "imperial" | null; country?: string | null; temperature_unit?: "c" | "f" | null } | null,
): string | null {
  if (user) return measurementDisplayUnit(metric, user.unit_system, user.country, user.temperature_unit ?? userTempUnit());
  const prefs = userMeasurementPrefs();
  return measurementDisplayUnit(metric, prefs.system, prefs.country, userTempUnit());
}

/** Allowed unit suggestions for a metric, with the preferred-system unit first. Free-text
 *  custom units are still allowed on top of these (see the add-measurement UnitField). */
export function metricUnitOptions(t: MetricType, system?: "metric" | "imperial"): string[] {
  const opts = UNIT_OPTIONS[t] ?? [];
  const pref = system === "imperial" ? IMPERIAL_DEFAULT_UNIT[t] : undefined;
  return pref ? [pref, ...opts.filter((u) => u !== pref)] : opts;
}

/** Unsupported measurements cannot supply a derived body-composition figure. */
export function normaliseKg(value:number,unit:string|null):number|null { return metricValueOrNull("weight",value,unit,"kg"); }
export function normaliseCm(value:number,unit:string|null):number|null { return metricValueOrNull("height",value,unit,"cm"); }

/** Friendly provenance label for a reading: the specific registered source if we
 *  have one, else the coarse observation-source label ("Manual", "Health app", …).
 *  Missing provenance is unknown and has no label. */
export function measurementSourceLabel(
  m: Pick<Measurement, "source_label" | "source_app"> & { source?: string | null },
): string {
  // Integration (registered source / coarse label) · sub-provider (the originating app under
  // Health Connect etc.), so a reading reads e.g. "Health Connect · Fitbit". TWIN: Android/iOS sourceLabel.
  if (!m.source?.trim()) return "";
  const base = m.source_label ?? SOURCE_LABEL[m.source] ?? m.source;
  return m.source_app ? `${base} · ${m.source_app}` : base;
}

/** Format a reading for display, e.g. "120/80 mmHg" or "79.6 kg". */
export function formatReading(m: Pick<Measurement, "metric_type" | "value" | "value2" | "unit">): string {
  const unit = m.unit ?? metricUnit(m.metric_type);
  const num = formatReadingValue;
  const body = metricIsPaired(m.metric_type) && m.value2 != null ? `${num(m.value)}/${num(m.value2)}` : num(m.value);
  return unit ? `${body} ${unit}` : body;
}

/** One reading figure: a whole number as is ("70", "8,210"), anything else to exactly one decimal
 *  ("154.3", "100.0"), thousands grouped. Reference bands and targets print through it too, so a converted band
 *  reads "70.3–140.5", never 70.27098. TWIN: Android/iOS `fmtReadingValue`. */
export function formatReadingValue(n: number): string {
  return groupThousands(Number.isInteger(n) ? String(n) : n.toFixed(1));
}

/** Commas in a printed number's whole part: "464072" → "464,072". For display only, never an input's
 *  text. TWIN: Android/iOS `groupThousands`. */
export function groupThousands(number: string): string {
  const [whole, ...rest] = number.split(".");
  return [whole.replace(/\B(?=(\d{3})+$)/g, ","), ...rest].join(".");
}

/** When a reading was taken. A day's total from a device carries a stamp that is no time of day (the
 *  phones' `dayTotalStamp`, noon; the connectors' `day_stamp`, 10:00 UTC), so it names its day only. TWIN: Android/iOS `readingWhen`. */
export function readingWhen(m: Pick<Measurement, "metric_type" | "custom_metric" | "source" | "measured_at">): string {
  const at = Date.parse(m.measured_at);
  const stamped = at % 60_000 === 0 && (zonedHhmm(m.measured_at) === "12:00" || at % 86_400_000 === 36_000_000);
  return stamped && isCumulativeMetric(m.metric_type, m.custom_metric) && !TYPED_SOURCES.includes(m.source ?? "") ? formatDate(m.measured_at) : formatDateTime(m.measured_at);
}

/** The line under a day's total: "Today so far", or its day. TWIN: Android `dayTotalCaption`. */
export function dayTotalCaption(day: string): string {
  return day === today() ? "Today so far" : formatDate(day);
}

/** A reference band as shown: "3.9–7.8", or a blood-pressure pair "90–120/60–80" when the second
 *  band is given. Text only — verdicts and the shaded band keep the full-precision values.
 *  TWIN: Android/iOS `fmtBand`, on tests/fixtures/measurement_band_format_v1.json. */
export function formatBand(low: number, high: number, low2?: number | null, high2?: number | null): string {
  const pair = low2 != null && high2 != null ? `/${formatReadingValue(low2)}–${formatReadingValue(high2)}` : "";
  return `${formatReadingValue(low)}–${formatReadingValue(high)}${pair}`;
}

/** Body mass index from weight (kg) and height (cm), rounded to 1 dp. */
export function computeBmi(weightKg: number, heightCm: number): number | null {
  if (!weightKg || !heightCm) return null;
  const m = heightCm / 100;
  return Math.round((weightKg / (m * m)) * 10) / 10;
}

// BMI alternatives — body-shape indices derived from waist/hip/height (a circumference
// captures central adiposity that BMI misses). Inputs are pre-normalised to cm by the
// caller (via normaliseCm). Twin: Android `ui/Metrics.kt` computeWhtr/computeWhr/computeBri
// — keep the formulas byte-identical. Category bands live beside `bmiCategory` in
// `web/src/lib/analytics.ts`.

/** Waist-to-height ratio (dimensionless). Healthy < 0.5. */
export function computeWhtr(waistCm: number, heightCm: number): number | null {
  if (!waistCm || !heightCm) return null;
  return Math.round((waistCm / heightCm) * 100) / 100;
}

/** Waist-to-hip ratio (dimensionless). Risk thresholds are sex-specific. */
export function computeWhr(waistCm: number, hipCm: number): number | null {
  if (!waistCm || !hipCm) return null;
  return Math.round((waistCm / hipCm) * 100) / 100;
}

/** Body Roundness Index — a visceral-adiposity estimate from waist & height.
 *  BRI = 364.2 − 365.5 × √(1 − [(WC / 2π) / (0.5 × H)]²), WC & H in the same unit. */
export function computeBri(waistCm: number, heightCm: number): number | null {
  if (!waistCm || !heightCm) return null;
  const ratio = waistCm / (2 * Math.PI) / (0.5 * heightCm);
  const inner = 1 - ratio * ratio;
  if (inner <= 0) return null; // impossible geometry (waist ≫ height) — guard the sqrt
  return Math.round((364.2 - 365.5 * Math.sqrt(inner)) * 10) / 10;
}

const TYPE_LABELS: Record<string, string> = {
  ...Object.fromEntries(EVENT_TYPES.map((t) => [t.value, t.label])),
  // Created programmatically (not in the EVENT_TYPES picker) but still labelled
  // wherever events surface (calendar, notifications, schedule list).
  supplement: "Supplement reminder",
  sleep: "Sleep reminder",
  checkin: "Daily check-in reminder",
  journal: "Journal reminder",
};
export function eventTypeLabel(t: EventType): string {
  return TYPE_LABELS[t] ?? t;
}

/**
 * Event types that are recurring "log something" nudges — the Reminders tab
 * collects exactly these (measurement readings, supplement doses, sleep logs,
 * cycle logs, assessment re-takes, daily check-ins), as opposed to one-off
 * appointments/tests/vaccinations which live on the Calendar. Mirrors the
 * backend `SELF_LOG_REMINDER_TYPES`; kept in one place so the Reminders filter
 * (and the history timeline, which excludes these) never silently drops or
 * mislabels a reminder kind again (it used to show only measurements, hiding
 * supplements — and reminders leaked into the timeline as "appointments").
 */
export const REMINDER_EVENT_TYPES: EventType[] = [
  "measurement",
  "supplement",
  "sleep",
  "cycle",
  "assessment",
  "checkin",
  "journal",
];
type Kind = { event_type: string; is_reminder?: boolean; recurrence_interval?: number | null };

/** A reminder by its type, or a custom one (type "other") the person made as a reminder.
 *  TWIN: Android ui/CalendarOrdering.kt ↔ iOS UI/CalendarOrdering.swift. */
export function isReminderEvent(event: Kind): boolean {
  return !!event.is_reminder || (REMINDER_EVENT_TYPES as string[]).includes(event.event_type);
}

/** What the Reminders page lists: every reminder, and each appointment still to come. A custom
 *  appointment stays on the calendar. TWIN: as `isReminderEvent`. */
export function showsInReminders(event: Kind & Pick<CalendarEvent, "status" | "scheduled_for">, todayIso: string): boolean {
  return isReminderEvent(event) ||
    (event.status === "scheduled" && event.event_type !== "other" && event.scheduled_for >= todayIso);
}

/** A reminder whose unanswered day is over once it passes ("hide past reminders"). A one-off custom
 *  reminder stays until someone answers it. TWIN: as `isReminderEvent`. */
export function reminderLapses(event: Kind): boolean {
  return isReminderEvent(event) && (event.event_type !== "other" || !!event.recurrence_interval);
}

/**
 * Badge for a *resolved* event outcome (done/cancelled/missed), or null for a
 * still-scheduled one. Single source of truth so every surface that shows an
 * event — schedule list, detail dialog, calendar — badges it identically.
 */
export function eventStatusBadge(
  status: EventStatus,
): { label: string; variant: "success" | "secondary" | "warning" } | null {
  switch (status) {
    case "completed":
      return { label: "Done", variant: "success" };
    case "cancelled":
      return { label: "Cancelled", variant: "secondary" };
    case "missed":
      return { label: "Missed", variant: "warning" };
    default:
      return null;
  }
}

export function recurrenceLabel(interval: number | null, unit: RecurrenceUnit | null): string | null {
  if (!interval || !unit) return null;
  if (interval === 1) return `Every ${unit}`;
  return `Every ${interval} ${unit}s`;
}

function startOfToday(): Date {
  return new Date(`${today()}T00:00:00`);
}

/** Human "in 3 days" / "today" / "5 days ago" from a YYYY-MM-DD date. */
export function relativeDay(iso: string): string {
  const target = new Date(iso + "T00:00:00");
  const days = Math.round((target.getTime() - startOfToday().getTime()) / 86_400_000);
  if (days === 0) return "Today";
  if (days === 1) return "Tomorrow";
  if (days === -1) return "Yesterday";
  if (days > 1) return `in ${days} days`;
  return `${Math.abs(days)} days ago`;
}

export function isOverdue(iso: string): boolean {
  return new Date(iso + "T00:00:00").getTime() < startOfToday().getTime();
}

// --- Event order and due reminders. TWIN: Android ui/CalendarOrdering.kt ↔ iOS UI/CalendarOrdering.swift
// (and the server's list order). Shared vectors: tests/fixtures/reminder_due_v1.json.
type Ordered = Pick<CalendarEvent, "id" | "scheduled_for" | "scheduled_time">;
type Due = Pick<CalendarEvent, "id" | "status" | "scheduled_for" | "reminder_due_at" | "remind">;
const compare = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

/** One day's events: by clock time, untimed last, then id. */
export function eventTimeOrder(a: Ordered, b: Ordered): number {
  return compare(a.scheduled_time?.trim() || "99:99", b.scheduled_time?.trim() || "99:99") || compare(a.id, b.id);
}

/** Events over several days: by day, then [eventTimeOrder]. */
export function eventChronologicalOrder(a: Ordered, b: Ordered): number {
  return compare(a.scheduled_for, b.scheduled_for) || eventTimeOrder(a, b);
}

// The server resolved the instant (`reminder_due_at`); without one, the start of its day (UTC).
const dueMs = (e: Due) => Date.parse(e.reminder_due_at ?? `${e.scheduled_for}T00:00:00Z`);

/** Reminders by the instant they are due, then id. */
export function reminderDueOrder(a: Due, b: Due): number {
  const x = dueMs(a), y = dueMs(b);
  return x === y ? compare(a.id, b.id) : x - y;
}

/** Due now: it is on, its instant has come and nobody has resolved it. */
export function isReminderDue(event: Due, nowMs: number): boolean {
  return event.remind !== false && event.status === "scheduled" && dueMs(event) <= nowMs;
}

/** Its day has passed, and a reminder isn't still to come: in a zone behind the reader's, a
 *  reminder dated yesterday can still be hours away. */
export function isEventOverdue(event: Due & Kind, nowMs: number): boolean {
  return event.status === "scheduled" && isOverdue(event.scheduled_for) &&
    (!isReminderEvent(event) || isReminderDue(event, nowMs));
}

export const ANY_TIME_TODAY = "Any time today";
export const REMINDER_ZONE_MISSING = "Time zone not set — review reminder";

/** A timed reminder that never named its zone, so its time is a guess. A regimen's reminder takes
 *  its zone from the regimen's own schedule and is not reviewed here. */
export function reminderZoneMissing(
  event: Kind & Pick<CalendarEvent, "scheduled_time" | "timezone" | "supplement_id">,
): boolean {
  return isReminderEvent(event) && !!event.scheduled_time?.trim() && !event.timezone && !event.supplement_id;
}

/** What a reminder's row adds about its time; null when the clock time says it all. */
export function reminderTimeNote(event: CalendarEvent, todayIso: string): string | null {
  if (event.status !== "scheduled" || !isReminderEvent(event)) return null;
  if (reminderZoneMissing(event)) return REMINDER_ZONE_MISSING;
  return !event.scheduled_time?.trim() && event.scheduled_for === todayIso ? ANY_TIME_TODAY : null;
}

// ISO civil dates stay at UTC midnight through every step, including skipped local midnights.
const parseCivilDate = (iso: string): Date => new Date(`${iso}T00:00:00Z`);
const toCivilIso = (d: Date): string => d.toISOString().slice(0, 10);

type RecurringEvent = {
  scheduled_for: string;
  recurrence_interval: number | null;
  recurrence_unit: RecurrenceUnit | null;
  recurrence_weekdays: string | null;
  recurrence_until: string | null;
  recurrence_count: number | null;
};

/**
 * The dates (YYYY-MM-DD) a (possibly recurring) event falls on within
 * [startIso, endIso] inclusive — so a *daily* reminder shows on every day of a
 * month view, a weekly one on each chosen weekday, etc. A one-off yields just its
 * own date if in range. Occurrences run forward from `scheduled_for` (the current
 * next occurrence; past ones are already separate resolved rows), honouring
 * specific weekdays, `recurrence_until`, and `recurrence_count`. Capped to avoid
 * runaway loops. Twin: Android ui/CalendarMonth.kt ↔ iOS UI/CalendarMonth.swift.
 * Mirrors app/services/schedule.py add_interval/next_occurrence_date: clamp from
 * the PREVIOUS occurrence, include the current date, and count it as remaining.
 */
export function occurrencesInRange(
  event: RecurringEvent,
  startIso: string,
  endIso: string,
): string[] {
  const start = parseCivilDate(event.scheduled_for);
  const rangeStart = parseCivilDate(startIso);
  const rangeEnd = parseCivilDate(endIso);
  const out: string[] = [];
  const interval = event.recurrence_interval ?? 0;
  const unit = event.recurrence_unit;

  if (!interval || !unit) {
    if (start >= rangeStart && start <= rangeEnd) out.push(event.scheduled_for);
    return out;
  }

  const until = event.recurrence_until ? parseCivilDate(event.recurrence_until) : null;
  const maxCount = event.recurrence_count ?? Number.POSITIVE_INFINITY;
  const HARD_CAP = 750; // safety bound on iterations

  const weekdays = unit === "week"
    ? [...new Set((event.recurrence_weekdays ?? "").split(",")
        .filter((s) => s.trim() !== "")
        .map(Number)
        .filter((d) => Number.isInteger(d) && d >= 0 && d <= 6))].sort((a, b) => a - b)
    : [];
  const iterationCap = weekdays.length ? HARD_CAP * 7 : HARD_CAP;
  const weekdayEnd = new Date(start);
  weekdayEnd.setUTCDate(weekdayEnd.getUTCDate() + HARD_CAP * 7); // preserve the weekday scan's horizon

  const cursor = new Date(start);
  for (let k = 0; k < iterationCap && cursor <= rangeEnd && k < maxCount; k++) {
    if (weekdays.length && cursor >= weekdayEnd) break;
    if (k > 0 && until && cursor > until) break;
    if (cursor >= rangeStart && cursor <= rangeEnd) out.push(toCivilIso(cursor));
    if (unit === "day") cursor.setUTCDate(cursor.getUTCDate() + interval);
    else if (unit === "week") {
      const dow = (cursor.getUTCDay() + 6) % 7; // Mon=0
      const later = weekdays.find((d) => d > dow);
      if (later !== undefined) cursor.setUTCDate(cursor.getUTCDate() + later - dow);
      else if (weekdays.length) cursor.setUTCDate(cursor.getUTCDate() - dow + interval * 7 + weekdays[0]!);
      else cursor.setUTCDate(cursor.getUTCDate() + interval * 7);
    } else if (unit === "month" || unit === "year") {
      const day = cursor.getUTCDate();
      cursor.setUTCDate(1);
      if (unit === "month") cursor.setUTCMonth(cursor.getUTCMonth() + interval);
      else cursor.setUTCFullYear(cursor.getUTCFullYear() + interval);
      const lastDay = new Date(Date.UTC(cursor.getUTCFullYear(), cursor.getUTCMonth() + 1, 0)).getUTCDate();
      cursor.setUTCDate(Math.min(day, lastDay));
    } else break;
  }
  return out;
}
