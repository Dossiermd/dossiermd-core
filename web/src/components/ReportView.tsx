import { measurementForComputation, measurementReviewLabel } from "@/lib/units";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { fmtDuration, sleepLegacyDurationText } from "@/lib/sleep";
import { Dna, Printer } from "lucide-react";
import { HubShareBlock } from "@/components/hubs/HubShareBlock";
import { FoodNutrientReference, type FoodNutrientInterpretation } from "@/components/FoodNutrientReference";
import { NUTRIENT_COPY } from "@/lib/nutrition";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { MeasurementChart } from "@/components/MeasurementChart";
import { MetricAnalyticsPanel } from "@/components/MetricAnalyticsPanel";
import { rangeVerdictLabel } from "@/lib/ranges";
import { egressSummaryState, readingStatus, type SummaryState } from "@/lib/measurementSummary";
import { MedicalDisclaimer } from "@/components/ui/disclaimer";
import { ageInYears, formatAge } from "@/lib/age";
import { FLAG_LABEL, flagVariant, referenceText, refSourceSuffix, resultValue } from "@/lib/labs";
import { documentName, documentTypeLabel, formatBytes } from "@/lib/documents";
import { vaccineName } from "@/lib/immunizations";
import { groupClinicalRecords, reportSectionLabel } from "@/lib/report";
import {
  drawableBand,
  isCumulativeMetric,
  measurementSeriesKey,
  metricIsPaired,
  metricLabel,
} from "@/lib/schedule";
import { doseLabel, FREQUENCY_LABELS, intakeTimingLabel } from "@/lib/supplements";
import { associationPhrase, isNotable, TIER_LABEL, tierBadgeClass } from "@/lib/triggers";
import type {
  Measurement,
  Report,
  ReportAssessment,
  ReportLabPanel,
  ReportMeasurement,
  ReportNutritionDay,
  ReportRecord,
  ReportSleepNight,
  ReportSleepSummary,
  ReportSupplement,
  ReportTriggerPack,
  ReportWorkout,
  SeriesSummary,
} from "@/lib/types";
import { cn, effectiveTimeZone, formatDate, isoDateInZone, titleCase, today } from "@/lib/utils";
import { recordDateGroup, recordDateLabel, recordDateRangeLabel } from "@/lib/records";
import { onsetAgeLabel } from "@/lib/recordOnset";
import { formatDistance, formatDuration, formatPace } from "@/lib/workouts";

/**
 * The ONE physician-report renderer — used by the public share-link viewer
 * (`ReportPage`, /report#token=…), the in-app Reports builder preview (`ReportsPage`),
 * and the print route (`ReportPrintPage`). Print-ready: chrome carries `print:hidden`,
 * cards flatten under print CSS, and the browser's "Save as PDF" produces the handout.
 */
export function ReportView({
  report: r,
  metaLine,
  onPrint,
  showPrint = true,
  forPrint = false,
  numberLocale,
}: {
  report: Report;
  numberLocale?: string;
  metaLine: string;
  /** Override the Print button (the builder preview routes to /reports/print so the
   *  surrounding app chrome never ends up in the PDF). Default: window.print(). */
  onPrint?: () => void;
  /** Hide the built-in Print button — for callers (the builder) that already provide
   *  their own print action, so there aren't two identical buttons. */
  showPrint?: boolean;
  /** Pin every collapsible section open — the chrome-free print route (and any
   *  final read-only physician view) so nothing is hidden behind a toggle on paper. */
  forPrint?: boolean;
}) {
  useFormatPreferences();
  const has = (s: Report["sections"][number]) => r.sections.includes(s);

  // Split records into clinically-meaningful groups so the report reads like a visit summary.
  const records = has("records") ? r.records : [];
  const {
    allergies,
    activeConditions,
    pastConditions,
    immunisations,
    medications: recordMeds,
    other: otherRecords,
  } = groupClinicalRecords(records);

  // Medications vs supplements (the supplements list carries both, tagged by `kind`).
  const supps = has("supplements") ? r.supplements : [];
  const medications = supps.filter((s) => s.kind === "medication");
  const supplements = supps.filter((s) => s.kind !== "medication");

  // Measurements → one time-series chart + analytics per metric (like the app's charts),
  // so the report has value beyond a single latest number.
  const measurementGroups = has("measurements") ? groupMeasurements(r.measurements) : [];
  // An offline report speaks for its export date, like every age in `people`.
  const asOf = r.people ? (isoDateInZone(r.generated_at, effectiveTimeZone()) ?? undefined) : undefined;
  const personOf = (id: string | undefined) => (id ? r.people?.[id] : undefined);
  const severalPeople = Object.keys(r.people ?? {}).length > 1;

  return (
    <>
      {/* Clinical header banner: identity at a glance. */}
      <header className="mb-6 flex flex-wrap items-start justify-between gap-4 border-b pb-5">
        <div className="flex min-w-0 items-center gap-3.5">
          {/* Name-seeded generated avatar — works on the public no-token page too. */}
          <GeneratedAvatar name={r.member_name} className="size-12" />
          <div className="min-w-0">
            <h1 className="font-serif text-[28px] font-semibold leading-tight tracking-tight">
              {r.member_name}
            </h1>
            {demographicLine(r.profile, asOf) && (
              <p className="mt-1 text-sm font-medium text-foreground/80">
                {demographicLine(r.profile, asOf)}
              </p>
            )}
            <p className="mt-0.5 text-xs text-muted-foreground">{metaLine}</p>
          </div>
        </div>
        {/* Hidden in the print output; the browser's "Save as PDF" turns this into a handout. */}
        {showPrint && (
          <Button
            variant="outline"
            className="shrink-0 print:hidden"
            onClick={onPrint ?? (() => window.print())}
          >
            <Printer className="mr-2 size-4" /> Print / Save PDF
          </Button>
        )}
      </header>

      {/* A shared hub, resolved live in egress mode — journals and private items
          are already gone server-side, and nothing says they existed. */}
      {r.hub && <HubShareBlock hub={r.hub} subject={r.profile} numberLocale={numberLocale} />}


      <div className="space-y-5">
        {/* Allergies first + flagged — the one thing a clinician must not miss. */}
        {has("records") && (
          <Section title="Allergies & intolerances" tone="alert">
            {allergies.length === 0 ? (
              <p className="text-sm text-muted-foreground">No known allergies recorded.</p>
            ) : (
              <div className="space-y-2">
                {allergies.map((rec, i) => (
                  <AllergyRow key={i} rec={rec} />
                ))}
              </div>
            )}
          </Section>
        )}

        {activeConditions.length > 0 && (
          <Section title="Active conditions">
            <div className="space-y-2">
              {activeConditions.map((rec, i) => (
                <RecordRow key={i} rec={rec} />
              ))}
            </div>
          </Section>
        )}
        {pastConditions.length > 0 && (
          <Section title="Past / resolved conditions">
            <div className="space-y-2">
              {pastConditions.map((rec, i) => (
                <RecordRow key={i} rec={rec} />
              ))}
            </div>
          </Section>
        )}

        {(medications.length > 0 || recordMeds.length > 0) && (
          <Section title="Current medications">
            <div className="space-y-2">
              {medications.map((s, i) => (
                <MedicationRow key={`s${i}`} s={s} />
              ))}
              {recordMeds.map((rec, i) => (
                <RecordMedRow key={`r${i}`} rec={rec} />
              ))}
            </div>
          </Section>
        )}

        {/* TWIN: Android/iOS ReportsScreen — an all-excluded window still shows its section
            and count. The count is always sent (0 by default), so only a positive one prints. */}
        {(measurementGroups.length > 0 || (has("measurements") && ((r.measurement_excluded_unconvertible ?? 0) > 0 || r.measurement_window))) && (
          <Section title={`Measurements & vitals${windowSuffix(r.window_days)}`}>
            {r.measurement_counts && <p>{r.measurement_counts.included} included of {r.measurement_counts.total} readings.</p>}
            {(r.measurement_excluded_unconvertible ?? 0) > 0 && <p>{r.measurement_excluded_unconvertible} excluded from calculations — Unit needs review.</p>}
            {r.measurement_window && (
              <p className="mb-3 text-xs text-muted-foreground">
                {measurementPeriod(r.measurement_window)}
              </p>
            )}
            <div className="space-y-6">
              {measurementGroups.map(({ memberId, series }) => {
                // Several people in one (offline) report: each gets their own named group, read
                // against their own age and sex, never the first person's.
                const person = personOf(memberId);
                const sex = has("profile") ? (person ?? r.profile)?.sex : null;
                return (
                  <div key={memberId ?? ""} className="space-y-6">
                    {person && severalPeople && <h4 className="border-b pb-1 text-base font-semibold">{person.name}</h4>}
                    {series.map((g, i) => (
                      <ReportMeasurementBlock
                        key={i}
                        readings={g}
                        summaries={r.measurement_summaries ?? []}
                        sex={sex === "male" || sex === "female" ? sex : null}
                        ageYears={person ? person.age : r.profile ? (ageInYears(r.profile, today())?.years ?? null) : null}
                        forPrint={forPrint}
                      />
                    ))}
                  </div>
                );
              })}
            </div>
          </Section>
        )}

        {has("labs") && r.labs.length > 0 && (
          <Section title="Lab / test results">
            <div className="space-y-4">
              {sortPanelsAbnormalFirst(r.labs).map((p, i) => (
                <LabPanelBlock key={i} panel={p} numberLocale={numberLocale} />
              ))}
            </div>
          </Section>
        )}

        {(immunisations.length > 0 || r.immunizations.length > 0) && (
          <Section title="Immunisations">
            <div className="space-y-2">
              {/* Structured doses from the Immunisations register… */}
              {r.immunizations.map((d, i) => (
                <div key={`d${i}`} className="rounded-md border bg-card p-3">
                  <div className="flex items-start justify-between gap-3">
                    <p className="min-w-0 text-sm font-medium">
                      {vaccineName(d.vaccine_code)}
                      {d.dose_number ? ` — dose ${d.dose_number}` : ""}
                    </p>
                    {d.given_on && (
                      <span className="shrink-0 text-xs text-muted-foreground">
                        {formatDate(d.given_on)}
                      </span>
                    )}
                  </div>
                  {(d.provider || d.lot) && (
                    <p className="text-xs text-muted-foreground">
                      {[d.provider, d.lot ? `lot ${d.lot}` : null].filter(Boolean).join(" · ")}
                    </p>
                  )}
                </div>
              ))}
              {/* …plus immunisation-type records (free-text entries). */}
              {immunisations.map((rec, i) => (
                <RecordRow key={`r${i}`} rec={rec} />
              ))}
            </div>
          </Section>
        )}

        {supplements.length > 0 && (
          <Section title="Supplements">
            {/* The report lists the regimen as planned, never as consumed nutrients. */}
            <p className="mb-2 text-xs text-muted-foreground">{NUTRIENT_COPY.plannedRegimen}</p>
            <div className="space-y-2">
              {supplements.map((s, i) => (
                <SupplementRow key={i} s={s} />
              ))}
            </div>
          </Section>
        )}

        {has("treatments") && r.treatments.length > 0 && (
          <Section title="Treatment cycles">
            <div className="space-y-2">
              {r.treatments.map((t, i) => (
                <div key={i} className="text-sm">
                  <p className="font-medium">
                    {t.regimen}{" "}
                    <span className="font-normal text-muted-foreground">
                      · {titleCase(t.status)}
                    </span>
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {t.cycle_length_days}-day cycles
                    {t.cycles_planned ? ` \u00d7 ${t.cycles_planned}` : " \u00b7 ongoing"}
                    {" \u00b7 started "}
                    {formatDate(t.started_on)}
                    {t.current_cycle != null ? ` \u00b7 currently cycle ${t.current_cycle}` : ""}
                  </p>
                  {t.notes && <p className="text-xs text-muted-foreground">{t.notes}</p>}
                </div>
              ))}
            </div>
          </Section>
        )}

        {has("lifestyle") && r.lifestyle && (
          <Section title="Lifestyle / social history">
            <div className="space-y-1.5 text-sm">
              {r.lifestyle.smoking_status && (
                <p>
                  <span className="font-medium">Smoking:</span>{" "}
                  {titleCase(r.lifestyle.smoking_status)}
                  {r.lifestyle.cigarettes_per_day != null &&
                    ` · ${r.lifestyle.cigarettes_per_day}/day`}
                  {r.lifestyle.smoking_years != null && ` · ${r.lifestyle.smoking_years} years`}
                  {r.lifestyle.smoking_quit_date &&
                    ` · quit ${formatDate(r.lifestyle.smoking_quit_date)}`}
                  {r.lifestyle.smoke_free_days != null &&
                    ` (${r.lifestyle.smoke_free_days} days smoke-free)`}
                </p>
              )}
              {r.lifestyle.alcohol_units_per_week != null && (
                <p>
                  <span className="font-medium">Alcohol:</span>{" "}
                  {r.lifestyle.alcohol_units_per_week} units/week (self-reported)
                </p>
              )}
            </div>
          </Section>
        )}

        {has("assessments") && r.assessments.length > 0 && (
          <Section title="Assessment scores">
            <div className="space-y-2">
              {r.assessments.map((a, i) => (
                <AssessmentRow key={i} a={a} />
              ))}
            </div>
          </Section>
        )}

        {has("nutrition") && r.nutrition.length > 0 && (
          <Section title={`Food diary${windowSuffix(r.window_days)}`}>
            {r.nutrition_note && (
              <p className="mb-2 rounded-md bg-muted/60 px-3 py-2 text-xs text-muted-foreground">
                {r.nutrition_note}
              </p>
            )}
            <div className="mb-3">
              <FoodNutrientReference
                identityKey={`report:${r.generated_at}`}
                meta={reportFoodInterpretation(r.nutrition)}
                subject={r.profile ? { birth_date: null, birth_year: r.profile.birth_year ?? null } : null}
              />
            </div>
            <div className="space-y-3">
              {r.nutrition.map((day) => (
                <NutritionDayBlock key={day.day} day={day} />
              ))}
            </div>
          </Section>
        )}

        {has("exercise") && r.exercise.length > 0 && (
          <Section title={`Exercise${windowSuffix(r.window_days)}`}>
            <div className="space-y-2">
              {r.exercise.map((w, i) => (
                <WorkoutRow key={i} w={w} />
              ))}
            </div>
          </Section>
        )}

        {has("sleep") && r.sleep && r.sleep.nights_logged > 0 && (
          <Section title={`Sleep${windowSuffix(r.window_days)}`}>
            <SleepBlock s={r.sleep} />
          </Section>
        )}

        {otherRecords.length > 0 && (
          <Section title="Other records">
            <div className="space-y-2">
              {otherRecords.map((rec, i) => (
                <RecordRow key={i} rec={rec} />
              ))}
            </div>
          </Section>
        )}

        {has("hereditary") && r.hereditary.length > 0 && (
          <Section title="Hereditary risk">
            <div className="space-y-2">
              {r.hereditary.map((h, i) => (
                <div
                  key={i}
                  className="flex items-start justify-between gap-3 rounded-md border bg-card p-3"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Dna className="size-4 shrink-0 text-muted-foreground" />
                      <span className="font-medium">{h.title}</span>
                    </div>
                    <p className="mt-0.5 text-xs text-muted-foreground">
                      {[
                        h.relation ?? (h.relative_name || "Relative"),
                        h.inheritance_pattern ? titleCase(h.inheritance_pattern) : null,
                        recordDateGroup(h).kind === "unknown" ? null : recordDateLabel(h),
                        onsetAgeLabel(h),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </p>
                  </div>
                </div>
              ))}
            </div>
          </Section>
        )}


        {has("cycle") && r.cycle && r.cycle.logged_days > 0 && (
          <Section title="Menstrual cycle">
            <div className="space-y-2 text-sm">
              <div className="grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-4">
                <StatTile label="Avg cycle" value={r.cycle.avg_cycle_length ? `${r.cycle.avg_cycle_length}d` : "—"} />
                <StatTile label="Avg period" value={r.cycle.avg_period_length ? `${r.cycle.avg_period_length}d` : "—"} />
                <StatTile label="Regularity" value={r.cycle.regularity ? r.cycle.regularity : "—"} />
                <StatTile label="Days logged" value={String(r.cycle.logged_days)} />
              </div>
              {r.cycle.last_period_start && (
                <p className="text-muted-foreground">
                  Last period started {formatDate(r.cycle.last_period_start)}.
                </p>
              )}
              {r.cycle.recent_period_starts.length > 0 && (
                <p className="text-muted-foreground">
                  Recent period starts:{" "}
                  {r.cycle.recent_period_starts
                    .map((d) => formatDate(d, { month: "short", day: "numeric" }))
                    .join(", ")}
                  .
                </p>
              )}
              {r.cycle.recent_symptoms.length > 0 && (
                <p className="text-muted-foreground">
                  Frequent symptoms: {r.cycle.recent_symptoms.join(", ")}.
                </p>
              )}
            </div>
          </Section>
        )}

        {has("triggers") && r.triggers.length > 0 && (
          <Section title="Trigger patterns">
            <p className="mb-3 text-sm text-muted-foreground">
              Self-matched patterns from the days before each attack, compared with the patient's
              own typical days. Associations only — a pattern may be a warning sign, never a proven
              cause.
            </p>
            <div className="space-y-3">
              {r.triggers.map((pack, i) => (
                <TriggerPackBlock key={i} pack={pack} />
              ))}
            </div>
          </Section>
        )}

        {/* What is on file, never the files themselves. */}
        {has("documents") && r.documents.length > 0 && (
          <Section title="Documents">
            <div className="space-y-2">
              {r.documents.map((d, i) => (
                <div key={i} className="rounded-md border bg-card p-3">
                  <p className="break-words text-sm font-medium">{documentName(d)}</p>
                  <p className="text-xs text-muted-foreground">
                    {[
                      severalPeople ? personOf(d.member_id)?.name : null,
                      documentTypeLabel(d.document_type),
                      d.document_date ? formatDate(d.document_date) : null,
                      formatBytes(d.size_bytes),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </p>
                </div>
              ))}
            </div>
          </Section>
        )}
      </div>

      {/* Disclaimer at the BOTTOM of the report (after the clinical content). */}
      <footer className="mt-8 border-t pt-5">
        <div className="rounded-md border bg-muted/40 p-3">
          <MedicalDisclaimer className="mt-0">
            This is a personal record-keeping summary shared by the patient — not a clinical
            document produced by a healthcare provider. Values, flags, and hereditary notes are
            informational, may be self-reported, and are not a diagnosis or medical advice.
          </MedicalDisclaimer>
        </div>
        <p className="mt-3 text-center text-xs text-muted-foreground">
          Read-only summary shared by the patient. Sections shown:{" "}
          {(r.sections as Report["sections"]).map((s) => reportSectionLabel(s)).join(", ")}.
        </p>
      </footer>
    </>
  );
}

/** One food-only metadata view over the report's days (each day carries its own). Null when an
 *  older report carries none, so no limit verdict is invented. TWIN: Android/iOS ReportsScreen. */
export function reportFoodInterpretation(days: Report["nutrition"]): FoodNutrientInterpretation | null {
  const metas = days.map((d) => d.nutrient_interpretation).filter((m): m is FoodNutrientInterpretation => !!m);
  if (metas.length === 0) return null;
  return {
    basis: "food_only",
    reference_version: metas[0].reference_version,
    references: metas[0].references,
    days: metas.flatMap((m) => m.days ?? []).sort((a, b) => (a.day < b.day ? -1 : a.day > b.day ? 1 : 0)),
    complete: metas.length === days.length && metas.every((m) => m.complete !== false),
  };
}

function Section({
  title,
  children,
  tone,
}: {
  title: string;
  children: React.ReactNode;
  tone?: "alert";
}) {
  return (
    <Card className={cn("print:border-muted print:shadow-none", tone === "alert" && "border-destructive/40")}>
      <CardHeader>
        <CardTitle className={tone === "alert" ? "text-destructive" : undefined}>{title}</CardTitle>
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}

/** " (last N days)" for the diary-style section titles when a window applies. */
function windowSuffix(windowDays: number | null): string {
  return windowDays ? ` (last ${windowDays} days)` : "";
}

/** A compact demographic line for the header banner (Sex · Age · Blood type · Deceased).
 *  Exported for tests. The payload carries no birth date (data minimisation), so an age is
 *  always "about"; a deceased person gets their age at death, never a present-day one. */
export function demographicLine(profile: Report["profile"], asOf = today()): string {
  if (!profile) return "";
  const age = ageInYears(profile, asOf);
  return [
    profile.sex ? titleCase(profile.sex) : null,
    profile.birth_year == null
      ? null
      : !age
        ? `b. ${profile.birth_year}`
        : profile.is_deceased
          ? `Died aged ${formatAge(age)} (b. ${profile.birth_year})`
          : `Age ${formatAge(age)} (b. ${profile.birth_year})`,
    profile.blood_type ? `Blood ${profile.blood_type}` : null,
    profile.is_deceased
      ? `Deceased${profile.deceased_on ? ` ${profile.deceased_on_approximate ? "~" : ""}${profile.deceased_on}` : ""}`
      : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** The report's zone belongs to its author, including when opened on another device. */
function measurementPeriod(window: NonNullable<Report["measurement_window"]>): string {
  const date = (instant: string, exclusive = false) => formatDate(
    isoDateInZone(Date.parse(instant) - (exclusive ? 1 : 0), window.tz) ?? "",
  );
  const start = window.start ? date(window.start) : null;
  const end = window.end_exclusive ? date(window.end_exclusive, true) : null;
  const period = [start, end].filter(Boolean).join(" – ") || "All history";
  return `${period} · ${window.tz}${window.assumed_utc ? " (assumed)" : ""}`;
}

/** Group readings by person, then into one array per metric series (preserving arrival order). */
function groupMeasurements(
  ms: ReportMeasurement[],
): { memberId: string | undefined; series: ReportMeasurement[][] }[] {
  const people = new Map<string | undefined, Map<string, ReportMeasurement[]>>();
  for (const m of ms) {
    const groups = people.get(m.member_id) ?? new Map<string, ReportMeasurement[]>();
    people.set(m.member_id, groups);
    // Via the shared helper, so a legacy `other:hrv` reading groups with a first-class
    // `hrv` one instead of splitting the same series across two rows of the report.
    const key = `${measurementSeriesKey(m)}|${m.metric_type === "other" ? m.unit ?? "" : ""}`;
    const g = groups.get(key);
    if (g) g.push(m);
    else groups.set(key, [m]);
  }
  return [...people].map(([memberId, groups]) => ({ memberId, series: [...groups.values()] }));
}

/** One metric series in the report: a time-series chart + the shared analytics panel (like
 *  the in-app Measurements page), or a compact latest-value row when there's a single reading. */
function reportReading(m: ReportMeasurement, i = 0): Measurement {
  return { ...m, id:`report-${i}`, member_id:"", value:m.value ?? NaN, notes:null, source:"manual" };
}

function ReportMeasurementBlock({ readings, summaries, sex, ageYears, forPrint }: {
  readings: ReportMeasurement[];
  /** The report-scoped complete summaries (egress-neutralised policy). */
  summaries: SeriesSummary[];
  sex: "male" | "female" | null;
  ageYears: number | null;
  forPrint?: boolean;
}) {
  if (!readings.length) return null;
  const checked = readings.map((m, i) => ({ m, reading: measurementForComputation(reportReading(m, i)) }));
  const excluded = checked.filter(({ reading }) => !reading).length;
  const series = checked.flatMap(({ m, reading }) => reading && m.counted_in_day_total !== false ? [reading] : [])
    .sort((a,b) => a.measured_at.localeCompare(b.measured_at));
  const first = readings[0];
  const unit = series[0]?.unit ?? "";
  const label = first.metric_type === "other" ? first.custom_metric || "Other" : metricLabel(first.metric_type);
  const cumulative = isCumulativeMetric(first.metric_type, first.custom_metric ?? undefined);
  // This series' report-scoped summary — figures, shares and the egress-resolved band.
  // An older payload without one reads as unavailable; there is no local fallback.
  // A server report's readings name no person: every one of its summaries is the same person's.
  const state = egressSummaryState(summaries.find((s) => s.metric_type === first.metric_type &&
    (first.member_id === undefined || s.member_id === first.member_id) &&
    (s.custom_metric ?? null) === (first.custom_metric ?? null) &&
    (first.metric_type !== "other" || (s.unit ?? "") === (first.unit ?? ""))));
  // The chart draws canonical values, the unit the policy is delivered in.
  const band = drawableBand(state.status === "ready" ? state.summary.resolved_range : null);
  return <div className="space-y-2">
    <p className="text-sm font-semibold">{label}{unit ? ` (${unit})` : ""}</p>
    {series.length > 0 && <MeasurementChart data={series} showControls={false} refLow={band.low ?? null} refHigh={band.high ?? null}
      ref2Low={band.value2Low ?? null} ref2High={band.value2High ?? null} target={band.target ?? null}
      yLabel={`${label}${unit ? ` (${unit})` : ""}`} cumulative={cumulative} />}
    <MetricAnalyticsPanel summaryState={state} displayUnit={null} metric={first.metric_type} unit={unit}
      cumulative={cumulative} sex={sex} ageYears={ageYears} forPrint={forPrint} sparseHint={false} />
    {excluded > 0 && <p>{excluded} excluded from calculations in the displayed readings — Unit needs review.</p>}
    {readings.map((m,i) => <VitalRow key={i} m={m} policy={state} />)}
  </div>;
}

/** Panels with any abnormal analyte first, so a clinician sees the flagged ones up top. */
function sortPanelsAbnormalFirst(panels: ReportLabPanel[]): ReportLabPanel[] {
  const abnormal = (p: ReportLabPanel) =>
    p.results.some((res) => res.flag && res.flag !== "normal" && res.flag !== "indeterminate");
  return [...panels].sort((a, b) => Number(abnormal(b)) - Number(abnormal(a)));
}

function StatTile({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md border bg-card p-2">
      <p className="text-[11px] uppercase tracking-wide text-muted-foreground">{label}</p>
      <p className="font-semibold capitalize">{value}</p>
    </div>
  );
}

function RecordRow({ rec }: { rec: ReportRecord }) {
  useFormatPreferences();
  const date = recordDateRangeLabel(rec);
  const isAllergy = rec.record_type === "allergy" || rec.record_type === "intolerance";
  return (
    <div className="rounded-md border bg-card p-3">
      <div className="flex items-start justify-between gap-3">
        <p className={cn("min-w-0 text-sm font-medium", isAllergy && "text-destructive")}>
          {rec.title}
        </p>
        {rec.is_hereditary && (
          <Badge variant="warning" className="shrink-0">
            Hereditary
          </Badge>
        )}
      </div>
      <p className={cn("text-xs", isAllergy ? "text-destructive/80" : "text-muted-foreground")}>
        {titleCase(rec.record_type)}
        {date ? ` · ${date}` : ""}
      </p>
      {rec.body && <p className="mt-1 whitespace-pre-wrap text-sm">{rec.body}</p>}
    </div>
  );
}

function AllergyRow({ rec }: { rec: ReportRecord }) {
  const det = (rec.details ?? {}) as { reaction?: string; severity?: string };
  return (
    <div className="rounded-md border border-destructive/30 bg-destructive/5 p-3">
      <div className="flex items-start justify-between gap-3">
        <p className="min-w-0 text-sm font-semibold text-destructive">{rec.title}</p>
        {det.severity && (
          <Badge variant="destructive" className="shrink-0">
            {titleCase(det.severity)}
          </Badge>
        )}
      </div>
      <p className="text-xs text-destructive/80">
        {titleCase(rec.record_type)}
        {det.reaction ? ` · ${det.reaction}` : ""}
      </p>
    </div>
  );
}

function MedicationRow({ s }: { s: ReportSupplement }) {
  const dose = doseLabel(s.dose, s.dose_unit);
  // The report carries the readable schedule ("Mon, Wed, Fri · 08:00") in `frequency`
  // (app/services/report_share.py), shown as-is; only a legacy value maps to its label.
  const freq =
    s.frequency && s.frequency in FREQUENCY_LABELS
      ? FREQUENCY_LABELS[s.frequency as keyof typeof FREQUENCY_LABELS]
      : s.frequency ?? "";
  const meta = [dose, freq, s.route, intakeTimingLabel(s.intake_timing)].filter(Boolean).join(" · ");
  return (
    <div className="rounded-md border bg-card p-3">
      <div className="flex flex-wrap items-center gap-1.5">
        <p className="text-sm font-medium">{s.name}</p>
        {s.brand && <span className="text-xs text-muted-foreground">{s.brand}</span>}
      </div>
      {meta && <p className="text-xs text-muted-foreground">{meta}</p>}
      {s.prescriber && <p className="text-xs text-muted-foreground">Prescriber: {s.prescriber}</p>}
    </div>
  );
}

/** A medication recorded as a MedicalRecord (record_type=medication), with its details. */
function RecordMedRow({ rec }: { rec: ReportRecord }) {
  useFormatPreferences();
  const det = (rec.details ?? {}) as {
    dose?: string | number;
    dose_unit?: string;
    frequency?: string;
    route?: string;
    prescriber?: string;
  };
  const meta = [
    det.dose != null ? `${det.dose}${det.dose_unit ? ` ${det.dose_unit}` : ""}` : null,
    det.frequency,
    det.route,
    recordDateGroup(rec).kind === "unknown" ? null : `since ${recordDateLabel(rec)}`,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="rounded-md border bg-card p-3">
      <p className="text-sm font-medium">{rec.title}</p>
      {meta && <p className="text-xs text-muted-foreground">{meta}</p>}
      {det.prescriber && <p className="text-xs text-muted-foreground">Prescriber: {det.prescriber}</p>}
    </div>
  );
}

/** One dated reading with its own Within/Above/Below-your-range flag against the report-scoped policy
 *  (`readingStatus`, never a built-in range); no policy, no flag. */
function VitalRow({ m, policy }: { m: ReportMeasurement; policy: SummaryState }) {
  useFormatPreferences();
  const checked = measurementForComputation(reportReading(m));
  // The row's block matched the summary on person, so the reading is the summary's person's.
  const status = policy.status === "ready"
    ? readingStatus({ ...reportReading(m), member_id: policy.summary.member_id ?? "" }, policy)
    : null;
  const label = m.metric_type === "other" ? m.custom_metric || "Other" : metricLabel(m.metric_type);
  const value = metricIsPaired(m.metric_type) && m.value2 != null ? `${m.value}/${m.value2}` : String(m.value ?? "—");
  return <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border bg-card px-3 py-2 text-sm">
    <span><span className="font-medium">{label}</span><span className="ml-2 text-xs text-muted-foreground">{formatDate(m.measured_at)}</span></span>
    <span>{value}{m.unit ? ` ${m.unit}` : ""}</span>
    {checked && <span>{checked.value}{checked.value2 != null ? `/${checked.value2}` : ""}{checked.unit ? ` ${checked.unit}` : ""}</span>}
    {!checked && <span>{measurementReviewLabel("unconvertible")}</span>}
    {m.counted_in_day_total === false && <span className="text-xs text-muted-foreground">Not added: another source gives this day's total</span>}
    {status && <Badge variant={status === "normal" ? "secondary" : "warning"}>{rangeVerdictLabel(status)}</Badge>}
  </div>;
}

function LabPanelBlock({ panel, numberLocale }: { panel: ReportLabPanel; numberLocale?: string }) {
  useFormatPreferences();
  return (
    <div className="rounded-md border bg-card p-3">
      <div className="flex items-baseline justify-between gap-3">
        <p className="text-sm font-medium">{panel.panel_name || titleCase(panel.panel_type)}</p>
        <span className="text-xs text-muted-foreground">
          {formatDate(panel.collected_on)}
          {panel.fasting ? " · fasting" : ""}
        </span>
      </div>
      {panel.results.length > 0 && (
        <table className="mt-2 w-full text-sm">
          <tbody>
            {panel.results.map((res, i) => (
              <tr key={i} className="border-t">
                <td className="py-1.5 pr-2">{res.analyte}</td>
                <td className="py-1.5 pr-2 text-right font-medium tabular-nums">
                  {resultValue(res, numberLocale)}
                </td>
                <td className="py-1.5 pr-2 text-right text-xs text-muted-foreground">
                  {referenceText({ analyte: res.analyte, unit: res.unit, ref_low: res.ref_low, ref_high: res.ref_high, ref_text: null }, numberLocale)}
                  {refSourceSuffix(res.ref_source)}
                </td>
                <td className="py-1.5 text-right">
                  {res.flag !== "normal" && res.flag !== "indeterminate" && (
                    <Badge variant={flagVariant(res.flag)}>{FLAG_LABEL[res.flag]}</Badge>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

/** One diary day: date + daily totals headline, then the entries by meal. */
function NutritionDayBlock({ day }: { day: ReportNutritionDay }) {
  useFormatPreferences();
  const macros = [
    day.total_protein_g != null ? `P ${Math.round(day.total_protein_g)}g` : null,
    day.total_carbs_g != null ? `C ${Math.round(day.total_carbs_g)}g` : null,
    day.total_fat_g != null ? `F ${Math.round(day.total_fat_g)}g` : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="rounded-md border bg-card p-3">
      <div className="flex items-baseline justify-between gap-3">
        <p className="text-sm font-medium">{formatDate(day.day)}</p>
        <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
          {day.total_calories != null ? `${Math.round(day.total_calories)} kcal` : ""}
          {day.total_calories != null && macros ? " · " : ""}
          {macros}
          {day.estimated_share >= 0.05
            ? ` · ~${Math.round(day.estimated_share * 100)}% approx`
            : ""}
        </span>
      </div>
      <table className="mt-2 w-full text-sm">
        <tbody>
          {day.entries.map((e, i) => (
            <tr key={i} className="border-t">
              <td className="w-24 py-1 pr-2 text-xs text-muted-foreground">{titleCase(e.meal)}</td>
              <td className="py-1 pr-2">
                {e.name}
                {e.estimated && (
                  <span className="ml-1.5 rounded border px-1 py-px text-[10px] text-muted-foreground">
                    approx
                  </span>
                )}
              </td>
              <td className="py-1 text-right text-xs text-muted-foreground tabular-nums">
                {e.calories != null ? `${Math.round(e.calories)} kcal` : ""}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function activityLabel(activityType: string): string {
  return titleCase(activityType.replace(/_/g, " "));
}

/** One workout: title/activity + date, then each exercise with its compact set lines. */
function WorkoutRow({ w }: { w: ReportWorkout }) {
  useFormatPreferences();
  // TWIN: Android/iOS ReportsScreen workout row; legacy minutes supply duration only.
  const seconds = w.duration_seconds ?? (w.duration_minutes != null ? w.duration_minutes * 60 : null);
  const distance = w.distance_km != null ? w.distance_km * 1000 : null;
  const meta = [
    activityLabel(w.activity_type),
    seconds != null ? (seconds === 0 ? "0s" : formatDuration(seconds)) : null,
    distance != null ? formatDistance(distance) : null,
    w.duration_seconds != null && w.duration_seconds > 0 && distance != null && distance > 0
      ? formatPace(distance, w.duration_seconds) : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className="rounded-md border bg-card p-3">
      <div className="flex items-baseline justify-between gap-3">
        <p className="min-w-0 text-sm font-medium">{w.title || activityLabel(w.activity_type)}</p>
        <span className="shrink-0 text-xs text-muted-foreground">{formatDate(w.performed_on)}</span>
      </div>
      {meta && <p className="text-xs text-muted-foreground">{meta}</p>}
      {w.exercises.length > 0 && (
        <ul className="mt-1.5 space-y-0.5 text-sm">
          {w.exercises.map((ex, i) => (
            <li key={i}>
              <span className="font-medium">{ex.name}</span>
              {ex.sets.length > 0 && (
                <span className="ml-2 text-xs text-muted-foreground tabular-nums">
                  {ex.sets.join(", ")}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Sleep summary tiles + the recent nights table.
 * TWIN: Android ui/ReportsScreen.kt ↔ iOS Screens/ReportsScreen.swift. */
function SleepBlock({ s }: { s: ReportSleepSummary }) {
  useFormatPreferences();
  const nights = s.nights ?? [];
  const eligible = s.eligible_nights ?? 0;
  const timed = s.in_bed_nights ?? 0;
  const label = eligible > 0 ? "Avg time asleep" : timed > 0
    ? "Time in bed — asleep time not recorded" : "Asleep time not recorded";
  const minutes = eligible > 0 ? s.avg_duration_min : timed > 0 ? s.avg_in_bed_min : null;
  return (
    <div className="space-y-2 text-sm">
      <div className="grid grid-cols-3 gap-x-4 gap-y-1">
        <StatTile label="Nights logged" value={String(s.nights_logged)} />
        <StatTile
          label={label}
          value={fmtDuration(minutes ?? null)}
        />
        <StatTile label="Avg quality" value={s.avg_quality != null ? `${s.avg_quality}/5` : "—"} />
      </div>
      <p className="text-xs text-muted-foreground">{eligible} eligible asleep nights · {timed} timed nights</p>
      {nights.length > 0 && (
        <table className="w-full text-sm">
          <tbody>
            {nights.map((n, i) => (
              <tr key={i} className="border-t">
                <td className="py-1 pr-2">{formatDate(n.night_of)}</td>
                <td className="py-1 pr-2 text-right tabular-nums">
                  <ReportSleepDuration n={n} />
                </td>
                <td className="py-1 pr-2 text-right text-xs text-muted-foreground">
                  {n.quality != null ? `quality ${n.quality}/5` : ""}
                </td>
                <td className="py-1 text-right text-xs text-muted-foreground">
                  {n.awakenings != null && n.awakenings > 0
                    ? `${n.awakenings} awakening${n.awakenings === 1 ? "" : "s"}`
                    : ""}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

/** Report rows have a derived span rather than the original timestamps. */
function ReportSleepDuration({ n }: { n: ReportSleepNight }) {
  const known = n.duration_basis === "device" || n.duration_basis === "reported";
  const label = n.duration_basis === "device" ? "Recorded asleep" : "Reported asleep";
  return (
    <>
      <p>{known && n.duration_min != null ? `${label} ${fmtDuration(n.duration_min)}` : "Asleep time not recorded"}</p>
      {n.in_bed_min != null && <p className="text-xs">Time in bed {fmtDuration(n.in_bed_min)}</p>}
      {n.legacy_duration_min != null && <p className="text-xs">{sleepLegacyDurationText(n.legacy_duration_min)}</p>}
      {known && n.duration_min != null && n.in_bed_min != null && n.duration_min > n.in_bed_min && (
        <p className="text-xs">Recorded asleep time exceeds time in bed — excluded from calculations.</p>
      )}
    </>
  );
}

/** One completed questionnaire: instrument + score/max + severity + interpretation. */
function AssessmentRow({ a }: { a: ReportAssessment }) {
  useFormatPreferences();
  return (
    <div className="rounded-md border bg-card p-3">
      <div className="flex items-start justify-between gap-3">
        <p className="min-w-0 text-sm font-medium">{a.label}</p>
        <span className="flex shrink-0 items-center gap-2">
          {a.severity && a.severity !== "none" && (
            <Badge variant="warning">{titleCase(a.severity)}</Badge>
          )}
          <span className="text-sm font-medium tabular-nums">
            {a.score}/{a.max_score}
          </span>
        </span>
      </div>
      <p className="text-xs text-muted-foreground">
        {formatDate(a.taken_on)}
        {a.interpretation ? ` · ${a.interpretation}` : ""}
      </p>
    </div>
  );
}

/** One condition pack's trigger analysis: a locked-progress line or a table of associations,
 *  with the pack's association-not-causation disclaimer printed as a footnote. */
function TriggerPackBlock({ pack }: { pack: ReportTriggerPack }) {
  const notable = pack.findings.filter((f) => isNotable(f.tier));
  const insufficient = pack.findings.filter((f) => f.tier === "insufficient");
  const remaining = Math.max(0, pack.attacks_needed - pack.attacks_logged);
  return (
    <div className="rounded-md border bg-card p-3">
      <p className="text-sm font-medium">{pack.label}</p>
      {pack.status === "locked" ? (
        <p className="mt-1 text-sm text-muted-foreground">
          {remaining} more {remaining === 1 ? "attack" : "attacks"} needed to reveal patterns (
          {pack.attacks_logged} of {pack.attacks_needed} logged).
        </p>
      ) : pack.mode === "interrupted_time_series" ? (
        <>
          {pack.change_label && (
            <p className="mt-1 text-xs text-muted-foreground">Since {pack.change_label}:</p>
          )}
          <table className="mt-2 w-full text-sm">
            <tbody>
              {pack.findings
                .filter((f) => f.before != null && f.after != null)
                .map((f, i) => (
                  <tr key={i} className="border-t align-top">
                    <td className="py-1.5 pr-2 font-medium">{f.label}</td>
                    <td className="whitespace-nowrap py-1.5 pr-2 text-right tabular-nums text-muted-foreground">
                      {f.before} → {f.after}
                    </td>
                    <td className="whitespace-nowrap py-1.5 text-right tabular-nums font-medium">
                      {f.delta != null && (f.delta > 0 ? `+${f.delta}` : f.delta)}
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </>
      ) : notable.length > 0 ? (
        <table className="mt-2 w-full text-sm">
          <tbody>
            {notable.map((f, i) => (
              <tr key={i} className="border-t align-top">
                <td className="py-1.5 pr-2">
                  <span className="font-medium">{f.label}</span>
                  <span className="block text-xs text-muted-foreground">{associationPhrase(f)}</span>
                </td>
                <td className="whitespace-nowrap py-1.5 pr-2 text-right text-xs tabular-nums text-muted-foreground">
                  {f.odds_ratio != null && (
                    <>
                      {f.odds_ratio.toFixed(1)}×
                      {f.ci_low != null && f.ci_high != null
                        ? ` (${f.ci_low.toFixed(1)}–${f.ci_high.toFixed(1)})`
                        : ""}
                    </>
                  )}
                </td>
                <td className="py-1.5 text-right">
                  <span
                    className={cn(
                      "inline-block rounded-full px-2 py-0.5 text-xs font-medium",
                      tierBadgeClass(f.tier),
                    )}
                  >
                    {TIER_LABEL[f.tier as keyof typeof TIER_LABEL] ?? f.tier}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="mt-1 text-sm text-muted-foreground">
          No clear patterns emerged across {pack.window_days} days of data.
        </p>
      )}
      {pack.status === "ready" && insufficient.length > 0 && (
        <p className="mt-2 text-xs text-muted-foreground">
          Not enough data yet to assess: {insufficient.map((f) => f.label).join(", ")}.
        </p>
      )}
      <p className="mt-2 border-t pt-2 text-[11px] leading-snug text-muted-foreground">
        {pack.disclaimer}
      </p>
    </div>
  );
}

function SupplementRow({ s }: { s: ReportSupplement }) {
  const dose = doseLabel(s.dose, s.dose_unit);
  // The readable schedule arrives in `frequency` — see MedicationRow.
  const freq =
    s.frequency && s.frequency in FREQUENCY_LABELS
      ? FREQUENCY_LABELS[s.frequency as keyof typeof FREQUENCY_LABELS]
      : s.frequency ?? "";
  const meta = [dose, s.form, freq, intakeTimingLabel(s.intake_timing)].filter(Boolean).join(" · ");
  return (
    <div className="rounded-md border bg-card p-3">
      <div className="flex flex-wrap items-center gap-1.5">
        <p className="text-sm font-medium">{s.name}</p>
        {s.brand && <span className="text-xs text-muted-foreground">{s.brand}</span>}
      </div>
      {meta && <p className="text-xs text-muted-foreground">{meta}</p>}
    </div>
  );
}
