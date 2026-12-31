// The measurement form's picker: three shortcut tiles and the searchable list behind "All".
// TWIN: Android `ui/MeasurementPicker.kt` ↔ iOS `UI/MeasurementPicker.swift`: the groups, the tile rule,
// the search words and the wording change together. BMI and head circumference are in the web list only.
import type { SelectOption } from "@/components/ui/searchable-select";
import { TYPED_SOURCES } from "./dayTotals";
import { accountDisplayUnit, formatReading, isCumulativeMetric, measurementSeriesKey, promotedMetricFor, seriesLabel } from "./schedule";
import type { Measurement, MetricType } from "./types";
import { measurementForComputation, measurementForDisplay } from "./units";
import { addDaysIso, formatDate, today } from "./utils";

/** The account, for the units of a reading. */
export type UnitAccount = Parameters<typeof accountDisplayUnit>[1];

/** Every metric a person can log, by group. */
export const METRIC_GROUPS: readonly { title: string; metrics: readonly MetricType[] }[] = [
  { title: "Heart and circulation", metrics: ["blood_pressure", "heart_rate", "resting_heart_rate", "hrv", "hrv_sdnn"] },
  { title: "Body", metrics: ["weight", "height", "bmi", "waist", "hip", "head_circumference", "temperature"] },
  { title: "Breathing and fitness", metrics: ["oxygen_saturation", "respiratory_rate", "peak_flow", "vo2max"] },
  { title: "Blood tests", metrics: ["blood_glucose", "inr"] },
  { title: "Activity and habits", metrics: ["steps", "calories_burned", "active_calories", "screen_time", "alcohol_units", "cigarettes"] },
];

const OWN_MEASUREMENTS = "Your own";
export const NEW_OWN_MEASUREMENT = "Add your own measurement";

/** Other words people search with. */
const METRIC_KEYWORDS: Record<string, string[]> = {
  blood_pressure: ["bp", "systolic", "diastolic"],
  heart_rate: ["pulse", "hr"],
  resting_heart_rate: ["pulse", "rhr"],
  hrv: ["heart rate variability"],
  hrv_sdnn: ["heart rate variability"],
  blood_glucose: ["sugar", "blood sugar"],
  temperature: ["fever"],
  oxygen_saturation: ["spo2", "o2"],
  respiratory_rate: ["breathing rate"],
  inr: ["clotting", "warfarin"],
  alcohol_units: ["drinks"],
  cigarettes: ["smoking"],
  other: ["other", "custom"],
};

const DEFAULT_SHORTCUTS = ["blood_pressure", "weight", "blood_glucose"];
const SHORTCUTS = 3;
const LISTED = new Set<string>(METRIC_GROUPS.flatMap((g) => g.metrics));

export const newestFirst = (rows: readonly Measurement[]) => [...rows].sort((a, b) => Date.parse(b.measured_at) - Date.parse(a.measured_at));

/** The series the person enters themselves, newest first: a synced step count never takes a shortcut. */
export function recentTypedSeries(readings: readonly Measurement[]): string[] {
  return [...new Set(newestFirst(readings)
    .filter((m) => TYPED_SOURCES.includes(m.source ?? ""))
    .filter((m) => LISTED.has(m.metric_type) || (m.metric_type === "other" && !!m.custom_metric?.trim()))
    .map(measurementSeriesKey))];
}

/** The person's existing custom series names, one spelling per series (trim, collapse spaces, ignore
 *  case, as the server does). Names now tracked as a first-class metric are left out. */
export function customMetricNames(readings: readonly Measurement[]): string[] {
  const names = new Map<string, string>();
  for (const m of readings) {
    const name = m.custom_metric?.trim();
    if (m.metric_type !== "other" || !name || promotedMetricFor(name)) continue;
    const key = name.replace(/\s+/g, " ").toLowerCase();
    if (!names.has(key)) names.set(key, name);
  }
  return [...names.values()].sort((a, b) => a.localeCompare(b));
}

/** The three shortcut tiles. The series the page `opened` on comes first and no tile moves when one is
 *  tapped; a series `picked` from the list that has no tile takes the last one. */
export function shortcutSeries(opened: string, picked: string, recent: readonly string[]): string[] {
  const tiles = [...new Set([opened, ...recent, ...DEFAULT_SHORTCUTS])].slice(0, SHORTCUTS);
  return tiles.includes(picked) ? tiles : [...tiles.slice(0, -1), picked];
}

/** The list: recent series first, then every metric by group, then the person's own series. */
export function measurementOptions(recent: readonly string[], own: readonly string[], hints: Record<string, string> = {}): SelectOption[] {
  const option = (group: string) => (series: string): SelectOption =>
    ({ value: series, label: seriesLabel(series), group, hint: hints[series], keywords: METRIC_KEYWORDS[series] });
  return [
    ...recent.slice(0, 4).map(option("Recent")),
    ...METRIC_GROUPS.flatMap((g) => g.metrics.map(option(g.title))),
    ...own.map((name) => option(OWN_MEASUREMENTS)(`other:${name}`)),
    { ...option(OWN_MEASUREMENTS)("other"), label: NEW_OWN_MEASUREMENT },
  ];
}

/** Each series' newest reading and its day, shown beside its name. A metric that is a daily total has
 *  none: one reading is not the day's figure. */
export function latestReadingHints(readings: readonly Measurement[], user: UnitAccount, day: string): Record<string, string> {
  const seen = new Set<string>();
  const hints: Record<string, string> = {};
  for (const m of newestFirst(readings)) {
    const series = measurementSeriesKey(m);
    if (seen.has(series) || isCumulativeMetric(m.metric_type, m.custom_metric)) continue;
    seen.add(series);
    const unit = accountDisplayUnit(m.metric_type, user);
    const shown = unit === null ? measurementForComputation(m) : measurementForDisplay(m, unit);
    if (!shown) continue;
    const taken = today(new Date(m.measured_at));
    const label = taken === day ? "Today" : taken === addDaysIso(day, -1) ? "Yesterday" : formatDate(taken, { day: "numeric", month: "short", ...(taken.slice(0, 4) !== day.slice(0, 4) ? { year: "numeric" } : {}) });
    hints[series] = `${formatReading(shown)} · ${label}`;
  }
  return hints;
}
