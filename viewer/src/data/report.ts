/**
 * The physician report, rebuilt from an archive.
 *
 * The live app assembles this server-side (`app/services/report_share.py assemble_report`)
 * and renders it with ONE component, `web/src/components/ReportView.tsx`. The viewer
 * reuses that renderer, so this module's only job is to produce the exact same `Report`
 * shape from archive rows — same grouping, same ordering, same privacy rules.
 *
 * **The privacy rules are not optional, offline or not.** A report is an egress artifact:
 * a user prints it and hands it to a clinician. So, exactly as the backend does:
 *
 * * Tier-2 (`exclude_from_processing`) records and documents are dropped.
 * * "Keep private" supplements/medications (contraception, HRT, PrEP) are dropped.
 * * Lifestyle carries smoking + alcohol STATUS only — the drug-use fields and every
 *   free-text note stay in the app, never in a report.
 * * Journal entries have no report section at all, by design.
 *
 * Two sections the backend derives but an archive cannot: `hereditary` (needs the
 * cross-unit relatedness BFS in `app/services/tree.py`) and `triggers` (needs the
 * case-crossover engine). Both come back empty rather than half-computed, and neither is
 * listed in `sections` by default, so the report never claims to show them.
 */
import { analyzeCycles, detectPeriodStarts } from "@/lib/cycle";
import { countedInDayTotal } from "@/lib/dayTotals";
import { describeSchedule, scheduleOf } from "@/lib/doseSchedule";
import { type FoodEvidence, isApprox } from "@/lib/nutrition";
import { normalizeSleepEntry, summarise } from "@/lib/sleep";
import { isCumulativeMetric } from "@/lib/schedule";
import { initialReportSections, REPORT_SECTION_KEYS } from "@/lib/report";
import { clampMeasurementWindow, measurementFetchBounds } from "@/lib/timeRange";
import { ageInYears } from "@/lib/age";
import { effectiveTimeZone, isoDateInZone } from "@/lib/utils";
import { cycleStatus } from "@/lib/treatment";
import { formatDistance, sessionDistanceM, sessionDurationSeconds } from "@/lib/workouts";
import type {
  FoodSource,
  Report,
  ReportAssessment,
  ReportDocument,
  ReportImmunizationItem,
  ReportLabPanel,
  ReportLifestyle,
  ReportMeasurement,
  ReportNutritionDay,
  ReportRecord,
  ReportSection,
  ReportSleepNight,
  ReportSupplement,
  ReportTreatment,
  ReportWorkout,
  WorkoutSession,
} from "@/lib/types";
import { type DocumentRow, toWorkoutSession, type LoadedRows, type MemberRow } from "./datasets";
import type { BootPayload } from "./contract";
import { archiveMeasurement, archiveMeasurementPolicy } from "./measurement";
import { archivedReference, foodInterpretationFor } from "./nutrientReference";
import {
  archivePolicies, archiveSummaryState, policyFor, reduceMeasurementSummary, seriesKeyOf, type SummaryWindow,
} from "./measurementSummary";

/** Per-series cap on charted readings, mirroring the backend's downsample budget: enough
 *  to draw a real line, few enough that a decade of CGM doesn't freeze a print preview. */
const MAX_POINTS_PER_SERIES = 200;
/** Same caps the backend applies (`report_share.py`), so a printed report stays a handout. */
const MAX_SLEEP_NIGHTS = 60;
const MAX_ASSESSMENTS = 40;
const MAX_WORKOUTS = 60;

/** Sections this builder can genuinely fill from an archive (web's canonical registry, which
 *  carries `documents` now, minus the two a server computes). */
export const VIEWER_REPORT_SECTIONS: ReportSection[] = REPORT_SECTION_KEYS.filter(
  (key) => key !== "hereditary" && key !== "triggers",
);

/** What a fresh offline report holds: the doctor-v1 safe defaults this builder can fill — no
 *  sensitive domain until the person ticks it. */
export const VIEWER_DEFAULT_SECTIONS: ReportSection[] = initialReportSections(VIEWER_REPORT_SECTIONS);

/** An explicit empty selection is refused, never widened into a default report. */
export class ReportSelectionError extends Error {
  constructor(readonly code: "report_sections_empty") {
    super("Choose at least one section to include.");
    this.name = "ReportSelectionError";
  }
}

export interface BuildReportOptions {
  archive?: BootPayload | null;
  measurementsComplete?: boolean;
  /** Whom the report is about. Omitted/empty = every person in the archive. */
  memberIds?: string[];
  /** Which sections to include; omitted = {@link VIEWER_DEFAULT_SECTIONS}; `[]` throws. */
  sections?: string[];
  /**
   * Bound measurements to N account-calendar days including the export day; other diary
   * sections retain their existing date-keyed policy for the N days before
   * {@link generatedAt}. Omitted = NO window: an archive is a snapshot, and "the last 90
   * days" of a two-year-old export is an empty report, not a useful one.
   */
  windowDays?: number | null;
  /** When this report was produced. Pass the archive's `manifest.created_at` — it is the
   *  honest "as of" for offline data. Defaults to now. */
  generatedAt?: string;
}

export function buildReport(rows: LoadedRows, opts: BuildReportOptions = {}): Report {
  const generatedAt = opts.generatedAt ?? new Date().toISOString();
  const windowDays = opts.windowDays ?? null;
  const chosen = opts.sections;
  if (chosen && chosen.length === 0) throw new ReportSelectionError("report_sections_empty");
  const sections = chosen
    ? REPORT_SECTION_KEYS.filter((key) => chosen.includes(key))
    : VIEWER_DEFAULT_SECTIONS;
  const want = (key: ReportSection) => sections.includes(key);

  const wanted = new Set(opts.memberIds ?? []);
  const members = (rows.members ?? []).filter((m) => wanted.size === 0 || wanted.has(m.id));
  const ids = new Set(members.map((m) => m.id));
  const mine = <T extends { member_id?: string | null }>(list: T[] | undefined): T[] =>
    (list ?? []).filter((row) => !row.member_id || ids.size === 0 || ids.has(row.member_id));

  const since = windowDays == null ? null : isoDaysBefore(generatedAt, windowDays);
  const after = (stamp: string | null | undefined) => !since || (stamp ?? "") >= since;
  const zone = effectiveTimeZone() || "UTC";
  const asOf = Date.parse(generatedAt);
  const measurementBounds = windowDays == null ? null : clampMeasurementWindow(
    measurementFetchBounds({ preset: "all" }, zone, asOf), windowDays,
  );
  const measurementEnd = measurementBounds ? (/\.\d{4,}/.test(generatedAt) ? generatedAt : new Date(asOf).toISOString()) : null;
  const measurementStart = measurementBounds ? new Date(measurementBounds.startMs).toISOString() : null;
  const measurement_window = {
    start: measurementStart,
    end_exclusive: measurementEnd,
    tz: zone,
    assumed_utc: false,
  };
  const startMicros = measurementStart == null ? null : measurementMicros(measurementStart);
  const endMicros = measurementEnd == null ? null : measurementMicros(measurementEnd);
  const measurementContains = (stamp: string | null | undefined) => {
    if (!measurementBounds) return true;
    const at = measurementMicros(stamp ?? "");
    return at != null && at >= startMicros! && at < endMicros!;
  };

  const records = want("records")
    ? mine(rows.records)
        .filter((r) => !r.exclude_from_processing)
        .sort(byDesc((r) => r.occurred_on ?? ""))
    : [];

  const nutrition = want("nutrition") ? nutritionOf(rows, ids, after) : [];
  // The same food-only metadata shape as the live report, against the archive's OWN
  // frozen reference, only for ONE person (several diets are never assessed together) and with
  // an unknown population. No reference in the archive → no metadata (scope sentences only).
  const reference = archivedReference(opts.archive);
  if (reference && members.length === 1) {
    const foods = (rows.food_entries ?? []).filter((f) => f.member_id === members[0].id) as FoodEvidence[];
    for (const day of nutrition) {
      day.nutrient_interpretation = foodInterpretationFor(foods.filter((f) => f.logged_on === day.day), reference, true);
    }
  }
  const measurementRows = want("measurements") && opts.measurementsComplete !== false ? (rows.measurements ?? []).filter(m =>
    (ids.size === 0 || ids.has(m.member_id)) && measurementContains(m.measured_at)) : [];
  const policy = archiveMeasurementPolicy(opts.archive);
  const included = measurementRows.filter(m => archiveMeasurement(m, policy) !== null).length;

  return {
    // The header is about a person; several people in one report read as a household
    // summary, which is exactly what "everyone" means here.
    member_name: members.map((m) => m.display_name).join(", "),
    generated_at: generatedAt,
    // An archive's report is a static file — there is nothing to expire, and the renderer
    // never shows this field (the caller passes its own meta line).
    expires_at: generatedAt,
    sections,
    window_days: windowDays,
    measurement_window,
    profile: want("profile") ? profileOf(members[0]) : null,
    records: records.map(toReportRecord),
    measurements: measurementsOf(measurementRows, policy, zone),
    measurement_summaries: opts.measurementsComplete === false ? [] : measurementSummariesOf(measurementRows, {
      archive: opts.archive ?? null, policy, generatedAt,
      window: { startMs: measurementStart == null ? null : Date.parse(measurementStart),
        endExclusiveMs: measurementEnd == null ? null : Date.parse(measurementEnd), tz: zone },
    }),
    people: Object.fromEntries(
      members.map((m) => [m.id, { name: m.display_name, age: ageInYears(m, isoDateInZone(generatedAt, zone) ?? generatedAt.slice(0, 10))?.years ?? null, sex: m.sex }]),
    ),
    measurement_counts: opts.measurementsComplete === false ? undefined : { total: measurementRows.length, included, excluded: measurementRows.length - included },
    measurement_excluded_unconvertible: measurementRows.length - included,
    measurement_unavailable_reason: opts.measurementsComplete === false ? "Measurement data unavailable — this archive could not deliver the complete dataset." :
      policy.status === "unsupported" ? "Unsupported measurement registry — calculations unavailable." : null,
    labs: want("labs") ? labsOf(rows, ids) : [],
    immunizations: want("records") ? mine(rows.immunizations).map(toReportImmunization) : [],
    // Hereditary risk needs the degree-of-relatedness walk that lives server-side; an
    // archive carries the relationships but not that algorithm, so the section stays out.
    hereditary: [],
    supplements: want("supplements") ? supplementsOf(rows, ids, generatedAt) : [],
    treatments: want("treatments") ? treatmentsOf(rows, ids, generatedAt) : [],
    lifestyle: want("lifestyle") ? lifestyleOf(rows, ids, generatedAt) : null,
    nutrition,
    exercise: want("exercise") ? exerciseOf(rows, ids, after) : [],
    sleep: want("sleep") ? sleepOf(rows, ids, after) : null,
    assessments: want("assessments") ? assessmentsOf(rows, ids) : [],
    documents: want("documents") ? documentsOf(rows, ids) : [],
    cycle: want("cycle") ? cycleOf(rows, ids) : null,
    // The trigger/pattern engine is server-side (case-crossover over episodes) — see the
    // module comment. Offline it is honestly absent rather than approximated.
    triggers: [],
    // The Art. 50 disclosure, only when the window actually holds estimated rows — claiming
    // a model was involved when none was would be its own inaccuracy. Mirrors
    // app/services/report_share.py NUTRITION_ESTIMATE_NOTE.
    nutrition_note: nutrition.some((d) => d.entries.some((e) => e.estimated))
      ? "Some entries below were estimated from a photo or a written description rather than measured or looked up, and are marked \u201capprox\u201d. Treat them as rough."
      : "",
  };
}

// --- sections ---------------------------------------------------------------------

function profileOf(member: MemberRow | undefined): Report["profile"] {
  if (!member) return null;
  return {
    name: member.display_name,
    sex: member.sex,
    birth_year: member.birth_year,
    is_deceased: member.is_deceased,
    deceased_on: member.deceased_on ?? null,
    deceased_on_approximate: member.deceased_on_approximate ?? false,
    blood_type: member.blood_type ?? null,
  };
}

function toReportRecord(r: NonNullable<LoadedRows["records"]>[number]): ReportRecord {
  return {
    record_type: r.record_type,
    title: r.title,
    body: r.body,
    occurred_on: r.occurred_on,
    ended_on: r.ended_on ?? null,
    occurred_on_approximate: r.occurred_on_approximate ?? false,
    date_precision: r.date_precision ?? null,
    occurred_year: r.occurred_year ?? null,
    is_hereditary: r.is_hereditary,
    details: (r.details as Record<string, unknown> | null) ?? null,
  };
}

function toReportImmunization(
  i: NonNullable<LoadedRows["immunizations"]>[number],
): ReportImmunizationItem {
  return {
    vaccine_code: i.vaccine_code,
    dose_number: i.dose_number ?? null,
    given_on: i.given_on ?? null,
    provider: i.provider ?? null,
    lot: i.lot ?? null,
  };
}

/**
 * One complete summary per person and series, reduced from the FULL selected rows (before
 * any thinning) against the archive's REPORT-scope policy — never the owner's, never a local
 * resolution. A series without an exported report policy gets none (the report says the summary
 * is unavailable). Several people with the same series are never joined into one summary: each
 * keeps their own, which the report view matches on person as well as series.
 */
function measurementSummariesOf(
  rows: NonNullable<LoadedRows["measurements"]>,
  context: { archive: BootPayload | null; policy: ReturnType<typeof archiveMeasurementPolicy>; generatedAt: string; window: SummaryWindow },
): NonNullable<Report["measurement_summaries"]> {
  const policies = archivePolicies(context.archive);
  if (policies.status !== "ready") return [];
  const keys = new Map<string, ReturnType<typeof seriesKeyOf>>();
  for (const m of rows) {
    const key = seriesKeyOf(m);
    keys.set(JSON.stringify([key.memberId, key.metric, key.customMetric, key.unit]), key);
  }
  const out: NonNullable<Report["measurement_summaries"]> = [];
  for (const key of keys.values()) {
    const policy = policyFor(policies.report, key);
    if (!policy) continue;
    const state = archiveSummaryState(() => reduceMeasurementSummary(rows, {
      scope: { key, window: context.window }, policy, generatedAt: context.generatedAt, complete: true, archive: context.policy,
    }));
    if (state.status === "ready") out.push(state.summary as NonNullable<Report["measurement_summaries"]>[number]);
  }
  return out;
}

/** A series split as on the server (`report_share.py` `_by_day_source`): the readings the report's
 *  chart adds up, then the per-day amounts another source already supplies for the day. */
function byDaySource(
  list: NonNullable<LoadedRows["measurements"]>,
  policy: ReturnType<typeof archiveMeasurementPolicy>,
  zone: string,
): NonNullable<LoadedRows["measurements"]>[] {
  if (!isCumulativeMetric(list[0].metric_type, list[0].custom_metric)) return [list, []];
  const usable = new Set(list.filter((m) => archiveMeasurement(m, policy) !== null));
  const counted = new Set(countedInDayTotal([...usable], (m) => isoDateInZone(m.measured_at, zone) ?? ""));
  const leftOut = (m: (typeof list)[number]) => usable.has(m) && !counted.has(m);
  return [list.filter((m) => !leftOut(m)), list.filter(leftOut)];
}

function measurementsOf(
  kept: NonNullable<LoadedRows["measurements"]>,
  policy: ReturnType<typeof archiveMeasurementPolicy>,
  zone: string,
): ReportMeasurement[] {
  // Per series, oldest→newest, thinned to a chartable number of points.
  const series = new Map<string, typeof kept>();
  for (const m of kept) {
    const key = JSON.stringify([m.member_id, m.metric_type, m.custom_metric ?? "", m.metric_type === "other" ? m.unit ?? "" : ""]);
    const list = series.get(key);
    if (list) list.push(m);
    else series.set(key, [m]);
  }
  const out: ReportMeasurement[] = [];
  for (const list of series.values()) {
    list.sort(byAsc((m) => m.measured_at));
    // Thinned apart: one source must not push the other's days off the chart.
    const [counted, leftOut] = byDaySource(list, policy, zone).map((part) => thin(part, MAX_POINTS_PER_SERIES));
    const drawn = new Set(counted);
    for (const m of [...counted, ...leftOut]) {
      const checked = archiveMeasurement(m, policy);
      out.push({
        member_id: m.member_id,
        metric_type: m.metric_type,
        custom_metric: m.custom_metric,
        unit: m.unit,
        measured_at: m.measured_at,
        value: m.value,
        value2: m.value2,
        canonical_value: checked?.canonical_value ?? null,
        canonical_value2: checked?.canonical_value2 ?? null,
        canonical_unit: checked?.canonical_unit ?? null,
        canonical_status: checked?.canonical_status ?? "unconvertible",
        canonical_version: checked?.canonical_version ?? null,
        counted_in_day_total: drawn.has(m),
      });
    }
  }
  return out.sort(byDesc((m) => m.measured_at));
}

function labsOf(rows: LoadedRows, ids: Set<string>): ReportLabPanel[] {
  return (rows.lab_panels ?? [])
    .filter((p) => ids.size === 0 || ids.has(p.member_id))
    // A "keep private" panel rides the archive but never a report, as on the server.
    .filter((p) => !p.exclude_from_processing)
    .sort(byDesc((p) => p.collected_on))
    .map((p) => ({
      panel_type: p.panel_type,
      panel_name: p.panel_name,
      collected_on: p.collected_on,
      fasting: p.fasting,
      results: (p.results ?? []).map((r) => ({
        analyte: r.analyte,
        value: r.value,
        value_text: r.value_text,
        unit: r.unit,
        ref_low: r.ref_low,
        ref_high: r.ref_high,
        // Older archives predate the field: unknown, never guessed.
        ref_source: r.ref_source ?? null,
        flag: r.flag,
      })),
    }));
}

function supplementsOf(
  rows: LoadedRows,
  ids: Set<string>,
  generatedAt: string,
): ReportSupplement[] {
  // A row from an archive that predates `schedule` reads its frequency's legacy schedule,
  // anchored at its start date or, failing that, the export date — as the regimen page does.
  const at = generatedAt.slice(0, 10);
  return (rows.supplements ?? [])
    .filter((s) => ids.size === 0 || ids.has(s.member_id))
    .filter((s) => s.active)
    // "Keep private" never leaves in a report.
    .filter((s) => !s.exclude_from_processing)
    .map((s) => ({
      name: s.name || "Supplement",
      brand: s.brand ?? null,
      dose: doseText(s.dose),
      dose_unit: s.dose_unit ?? null,
      form: s.form ?? null,
      // The readable schedule, worded exactly as `report_share.py` sends it
      // (`describe_schedule(effective_schedule(s))`: raw 24-hour times, no clock formatter) —
      // ReportView prints a value that isn't a legacy frequency key as-is.
      frequency: describeSchedule(scheduleOf(s, at)),
      // Old archives carry the boolean this field replaced.
      intake_timing: s.intake_timing ?? (s.with_food ? "with_food" : null),
      kind: s.kind ?? "supplement",
      route: s.route ?? null,
      prescriber: s.prescriber ?? null,
    }));
}

function treatmentsOf(
  rows: LoadedRows,
  ids: Set<string>,
  generatedAt: string,
): ReportTreatment[] {
  // The regimen name IS a diagnosis, so "Keep private" holds here exactly as it does for
  // supplements and exactly as it does server-side in `report_share.collect_treatments`.
  // An archive is the owner's own copy, but a report built FROM it is still a report.
  const at = generatedAt.slice(0, 10);
  return (rows.treatment_cycles ?? [])
    .filter((t) => ids.size === 0 || ids.has(t.member_id))
    .filter((t) => !t.exclude_from_processing)
    .sort(byDesc((t) => t.started_on))
    .map((t) => ({
      regimen: t.regimen || "Treatment",
      status: t.status,
      started_on: t.started_on,
      cycle_length_days: t.cycle_length_days,
      cycles_planned: t.cycles_planned ?? null,
      // As of the EXPORT date, not today — the whole point of an archive's report.
      current_cycle: t.status === "active" ? cycleStatus(t, at).cycle : null,
      notes: t.notes ?? null,
    }));
}

function lifestyleOf(
  rows: LoadedRows,
  ids: Set<string>,
  generatedAt: string,
): ReportLifestyle | null {
  const sh = (rows.social_histories ?? []).find((s) => ids.size === 0 || ids.has(s.member_id));
  if (!sh) return null;
  const quit = sh.smoking_quit_date ?? null;
  return {
    smoking_status: sh.smoking_status ?? null,
    smoking_quit_date: quit,
    smoke_free_days: quit ? Math.max(0, daysBetweenIso(quit, generatedAt.slice(0, 10))) : null,
    cigarettes_per_day: sh.cigarettes_per_day ?? null,
    smoking_years: sh.smoking_years ?? null,
    alcohol_units_per_week: sh.alcohol_units_per_week ?? null,
    // alcohol_notes / drug_use_notes are DELIBERATELY absent: they never ride a report.
  };
}

function nutritionOf(
  rows: LoadedRows,
  ids: Set<string>,
  after: (stamp: string | null | undefined) => boolean,
): ReportNutritionDay[] {
  const days = new Map<string, ReportNutritionDay>();
  const entries = (rows.food_entries ?? [])
    .filter((f) => (ids.size === 0 || ids.has(f.member_id)) && after(f.logged_on))
    .sort(byAsc((f) => `${f.logged_on}:${f.meal}:${String(f.position ?? 0).padStart(4, "0")}`));
  for (const f of entries) {
    let day = days.get(f.logged_on);
    if (!day) {
      day = {
        day: f.logged_on,
        entries: [],
        estimated_share: 0,
        total_calories: null,
        total_protein_g: null,
        total_carbs_g: null,
        total_fat_g: null,
      };
      days.set(f.logged_on, day);
    }
    const n = f.nutrients ?? {};
    day.entries.push({
      meal: f.meal,
      name: f.name || "Food",
      calories: n.calories ?? null,
      protein_g: n.protein_g ?? null,
      carbs_g: n.carbs_g ?? null,
      fat_g: n.fat_g ?? null,
      // The offline report is handed to a clinician too, so provenance rides along here
      // exactly as it does on the live one.
      source: (f.source ?? "manual") as FoodSource,
      estimated: isApprox(f.source),
    });
  }
  for (const day of days.values()) {
    day.total_calories = total(day.entries.map((e) => e.calories));
    day.total_protein_g = total(day.entries.map((e) => e.protein_g));
    day.total_carbs_g = total(day.entries.map((e) => e.carbs_g));
    day.total_fat_g = total(day.entries.map((e) => e.fat_g));
    // Calorie-weighted, matching the server's own share (app/services/report_share.py).
    const kcal = day.entries.reduce((sum, e) => sum + (e.calories ?? 0), 0);
    const est = day.entries.reduce((sum, e) => sum + (e.estimated ? (e.calories ?? 0) : 0), 0);
    day.estimated_share = kcal > 0 ? Math.round((est / kcal) * 1000) / 1000 : 0;
  }
  return [...days.values()].sort(byDesc((d) => d.day));
}

function exerciseOf(
  rows: LoadedRows,
  ids: Set<string>,
  after: (stamp: string | null | undefined) => boolean,
): ReportWorkout[] {
  return (rows.workouts ?? [])
    .filter((w) => (ids.size === 0 || ids.has(w.member_id)) && after(w.performed_on))
    // Newest day first. The archive doesn't export a session's within-day `position`, so
    // same-day sessions keep the order the exporter wrote them in.
    .sort(byDesc((w) => w.performed_on))
    .slice(0, MAX_WORKOUTS)
    .map((row) => {
      const ws = toWorkoutSession(row);
      const distance = sessionDistanceM(ws);
      const seconds = sessionDurationSeconds(ws);
      const hasDuration =
        seconds > 0 ||
        (ws.moving_seconds != null && Number.isFinite(ws.moving_seconds) && ws.moving_seconds >= 0) ||
        (ws.source === "strava" && ws.duration_min != null &&
          Number.isFinite(ws.duration_min * 60) && ws.duration_min >= 0);
      return {
        performed_on: ws.performed_on,
        activity_type: ws.activity_type,
        title: ws.title,
        duration_seconds: hasDuration ? seconds : null,
        // Compatibility projection for installed clients; new calculations use seconds.
        duration_minutes: hasDuration ? Math.floor(seconds / 60 + 0.5) : null,
        distance_km: distance > 0 ? distance / 1000 : null,
        exercises: ws.exercises.map((ex) => ({
          name: ex.name || "Exercise",
          sets: ex.sets.filter((s) => s.completed).map(setLine).filter(Boolean),
        })),
      };
    });
}

/** One logged set as a display-ready line ("60 × 8", "5.20 km · 28:30") — the same
 *  composition the backend's `_set_line` produces, so a report reads identically. */
function setLine(s: WorkoutSession["exercises"][number]["sets"][number]): string {
  const parts: string[] = [];
  if (s.weight != null && s.reps != null) parts.push(`${tidy(s.weight)} × ${s.reps}`);
  else if (s.reps != null) parts.push(`× ${s.reps}`);
  if (s.distance_m) parts.push(formatDistance(s.distance_m));
  if (s.duration_seconds != null && Number.isFinite(s.duration_seconds) && s.duration_seconds > 0) {
    const mm = Math.floor(s.duration_seconds / 60);
    const ss = Math.round(s.duration_seconds % 60);
    parts.push(`${mm}:${String(ss).padStart(2, "0")}`);
  }
  return parts.join(" · ");
}

function sleepOf(
  rows: LoadedRows,
  ids: Set<string>,
  after: (stamp: string | null | undefined) => boolean,
): Report["sleep"] {
  const entries = (rows.sleep_entries ?? []).map(normalizeSleepEntry)
    .filter((s) => (ids.size === 0 || ids.has(s.member_id)) && after(s.night_of))
    .sort(byDesc((s) => s.night_of));
  if (entries.length === 0) return null;
  const nights: ReportSleepNight[] = entries.map((s) => ({
    night_of: s.night_of,
    duration_min: s.duration_min,
    duration_basis: s.duration_basis,
    in_bed_min: s.in_bed_min,
    legacy_duration_min: s.legacy_duration_min,
    quality: s.quality,
    awakenings: s.awakenings,
  }));
  const summary = summarise(entries);
  // A household report counts person-nights; the shared reducer counts one person's dates.
  const perMember = [...new Set(entries.map((s) => s.member_id))]
    .map((id) => summarise(entries.filter((s) => s.member_id === id)));
  return {
    nights_logged: perMember.reduce((n, s) => n + s.nightsLogged, 0),
    eligible_nights: perMember.reduce((n, s) => n + s.eligibleNights, 0),
    avg_duration_min: summary.duration == null ? null : roundHalfAway(summary.duration),
    avg_in_bed_min: summary.inBedDuration == null ? null : roundHalfAway(summary.inBedDuration),
    in_bed_nights: perMember.reduce((n, s) => n + s.inBedNights, 0),
    avg_quality: summary.quality == null ? null : roundHalfAway(summary.quality, 1),
    nights: nights.slice(0, MAX_SLEEP_NIGHTS),
  };
}

function assessmentsOf(rows: LoadedRows, ids: Set<string>): ReportAssessment[] {
  return (rows.assessments ?? [])
    .filter((a) => ids.size === 0 || ids.has(a.member_id))
    .sort(byDesc((a) => a.taken_on))
    .slice(0, MAX_ASSESSMENTS)
    .map((a) => ({
      questionnaire_key: a.questionnaire_key,
      // The instrument's display name lives in the server's questionnaire catalog, which
      // no archive carries — the key is the honest label offline (PHQ9, GAD7, …).
      label: a.questionnaire_key.toUpperCase(),
      taken_on: a.taken_on,
      score: a.score,
      max_score: a.max_score,
      severity: a.severity,
      interpretation: a.interpretation,
    }));
}

/** An image slice, including one off a hospital CD, which is often stored as plain bytes. TWIN:
 *  `_is_scan_image` in `app/services/report_share.py`. */
export function isScanImage(contentType: string, filename: string): boolean {
  if (contentType === "application/octet-stream") {
    return !/\.(?!(?:dcm|dicom|ima|img|mr|ct)$)[a-z][a-z0-9]*$/i.test(filename);
  }
  return contentType === "application/dicom" || contentType.startsWith("image/");
}

function documentsOf(rows: LoadedRows, ids: Set<string>): ReportDocument[] {
  // Privacy follows the links, as on the server (`app/services/private_egress.py`): a file linked
  // to a private record, or to a record or study this copy can't resolve, stays out.
  const openRecords = new Map(
    (rows.records ?? []).filter((r) => !r.exclude_from_processing).map((r) => [r.id, r.member_id]),
  );
  const linksOpen = (row: { member_id: string; linked_record_ids?: string[] | null }) =>
    (row.linked_record_ids ?? []).every((id) => openRecords.get(id) === row.member_id);
  const allCollections = new Map((rows.collections ?? []).map((c) => [c.id, c]));
  const isOpen = (d: DocumentRow) => {
    const c = d.collection_id ? allCollections.get(d.collection_id) : undefined;
    return !d.exclude_from_processing && linksOpen(d) && (!d.collection_id || (!!c && linksOpen(c)));
  };
  // A study holding anything private keeps its name out; its other files are listed one by one.
  const mixed = new Set((rows.documents ?? []).filter((d) => !isOpen(d)).map((d) => d.collection_id));
  const collections = new Map(
    [...allCollections].filter(([id, c]) => c.document_type === "imaging" && !c.files_left_out && !mixed.has(id)),
  );
  const studies = new Map<string, { line: ReportDocument; name: string; count: number }>();
  const out: ReportDocument[] = [];
  const kept = (rows.documents ?? [])
    .filter((d) => ids.size === 0 || ids.has(d.member_id))
    // Tier-2 documents never ride a report — the file bytes never do either, only this
    // metadata (hand out a share link for the file itself).
    .filter(isOpen)
    // A file the security check removed is left out, as the server's report does
    // (`app/services/report_share.py`, scan_status != blocked); a pending one stays.
    .filter((d) => d.scan_status !== "blocked")
    .sort(byDesc((d) => d.document_date ?? ""));
  for (const d of kept) {
    // One line per scan study, not one per image slice. A written report filed with the scan,
    // an image the person named, images dated differently and every other folder's files stay
    // apart. The line counts its files, so none is folded in unseen. TWIN: the server's
    // report (`app/services/report_share.py`).
    const groups = d.document_type === "imaging" && isScanImage(d.content_type, d.filename) && !d.display_name;
    const study = groups && d.collection_id ? collections.get(d.collection_id) : undefined;
    const key = `${study?.id}|${d.document_date}`;
    const listed = study && studies.get(key);
    if (listed) {
      listed.count += 1;
      listed.line.size_bytes += d.size_bytes;
      listed.line.display_name = `${listed.name} (${listed.count} files)`;
      continue;
    }
    const item: ReportDocument = {
      member_id: d.member_id,
      filename: d.filename,
      display_name: study ? study.name : d.display_name,
      document_type: d.document_type,
      document_date: d.document_date,
      size_bytes: d.size_bytes,
    };
    out.push(item);
    if (study) studies.set(key, { line: item, name: study.name, count: 1 });
  }
  return out;
}

function cycleOf(rows: LoadedRows, ids: Set<string>): Report["cycle"] {
  const logs = (rows.cycle_logs ?? [])
    .filter((c) => ids.size === 0 || ids.has(c.member_id))
    // A "keep private" day rides the archive but never a report, as on the server.
    .filter((c) => !c.exclude_from_processing);
  if (logs.length === 0) return null;
  // Reuse the app's own cycle maths (`web/src/lib/cycle.ts`) rather than a second
  // definition — the same statistics the Cycle page shows.
  const stats = analyzeCycles(logs);
  const counts = new Map<string, number>();
  for (const log of logs) {
    for (const symptom of log.symptoms ?? []) counts.set(symptom, (counts.get(symptom) ?? 0) + 1);
  }
  return {
    logged_days: logs.length,
    last_period_start: stats.lastPeriodStart,
    avg_cycle_length: stats.avgCycleLength,
    avg_period_length: stats.avgPeriodLength,
    regularity: stats.regularity === "unknown" ? null : stats.regularity,
    recent_period_starts: detectPeriodStarts(logs).slice(-6),
    recent_symptoms: [...counts.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, 6)
      .map(([symptom]) => symptom),
  };
}

// --- helpers ----------------------------------------------------------------------

/** JavaScript already prints 1000.0 as "1000"; this only guards the null case. */
function doseText(dose: number | null | undefined): string | null {
  return dose == null ? null : String(dose);
}

function tidy(n: number): number | string {
  return Number.isInteger(n) ? n : Number(n.toFixed(2));
}

/** Half away from zero. TWIN: the live report's `_round_half_away`
 *  (app/services/report_share.py) runs the same float steps, so a live and an offline sleep
 *  summary agree on 450.5 minutes and a 3.25 quality. */
function roundHalfAway(value: number, places = 0): number {
  const scale = 10 ** places;
  return (Math.sign(value) * Math.floor(Math.abs(value) * scale + 0.5)) / scale;
}

function total(values: (number | null)[]): number | null {
  const present = values.filter((v): v is number => v != null);
  return present.length ? Math.round(present.reduce((a, b) => a + b, 0) * 10) / 10 : null;
}

/** Even-stride thinning that always keeps the first and last reading, so the series still
 *  starts and ends where the data does. */
function thin<T>(list: T[], max: number): T[] {
  if (list.length <= max) return list;
  const step = (list.length - 1) / (max - 1);
  const out: T[] = [];
  for (let i = 0; i < max; i++) out.push(list[Math.round(i * step)]);
  return out;
}

function byAsc<T>(key: (row: T) => string): (a: T, b: T) => number {
  return (a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0);
}

function byDesc<T>(key: (row: T) => string): (a: T, b: T) => number {
  return (a, b) => (key(a) < key(b) ? 1 : key(a) > key(b) ? -1 : 0);
}

/** ISO date `days` before the given instant (UTC-noon anchored, so DST never shifts it). */
function isoDaysBefore(instant: string, days: number): string {
  const at = Date.parse(`${instant.slice(0, 10)}T12:00:00Z`);
  return new Date(at - days * 86_400_000).toISOString().slice(0, 10);
}

function daysBetweenIso(fromIso: string, toIso: string): number {
  const a = Date.parse(`${fromIso}T12:00:00Z`);
  const b = Date.parse(`${toIso}T12:00:00Z`);
  return Math.round((b - a) / 86_400_000);
}

/** Preserve archive timestamp precision, including offset-bearing fractional seconds. */
function measurementMicros(stamp: string): bigint | null {
  const parts = /^(.*T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})$/.exec(stamp);
  if (!parts) return null;
  const seconds = Date.parse(parts[1] + parts[3]);
  return Number.isFinite(seconds) ? BigInt(seconds) * BigInt(1000) + BigInt((parts[2] ?? "").padEnd(6, "0")) : null;
}
