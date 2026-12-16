import hubs from "../../fixtures/hubs.json";
import hubData from "../../fixtures/hub_data.json";
/**
 * The fixture archive, typed.
 *
 * `viewer/fixtures/` holds one JSON file per dataset — a small but field-realistic family
 * (two people, a photo, three documents, two lab panels, a month of readings, a private
 * medication, …) shaped exactly like the rows a real export writes. Two consumers:
 * `scripts/build-fixture-shards.mjs` turns them into a fake unzipped archive for
 * `npm run dev`, and the unit tests read them from here.
 *
 * The casts are essential in one direction only: TypeScript widens a JSON import's
 * literals (`"condition"` becomes `string`), so a `satisfies` check would fail on every
 * enum field for no good reason. What the cast still catches is a field whose TYPE is
 * wrong, and the `satisfies` on the registry below catches a missing or misnamed dataset.
 * The deeper "are these rows actually shaped like an archive's?" checks are runtime
 * assertions in `fixtures.test.ts`.
 */
import type { ArchiveManifest, DatasetKey, PreviewEntry } from "~/data/contract";
import type { DatasetRows } from "~/data/datasets";
import recordExplanations from "../../fixtures/record_explanations.json";
import annotations from "../../fixtures/annotations.json";
import assessments from "../../fixtures/assessments.json";
import careProviders from "../../fixtures/care_providers.json";
import collections from "../../fixtures/collections.json";
import cycleLogs from "../../fixtures/cycle_logs.json";
import cyclePreferences from "../../fixtures/cycle_preferences.json";
import dailyCheckins from "../../fixtures/daily_checkins.json";
import documents from "../../fixtures/documents.json";
import doses from "../../fixtures/doses.json";
import episodes from "../../fixtures/episodes.json";
import events from "../../fixtures/events.json";
import foodEntries from "../../fixtures/food_entries.json";
import geneticVariants from "../../fixtures/genetic_variants.json";
import immunizations from "../../fixtures/immunizations.json";
import insuranceClaims from "../../fixtures/insurance_claims.json";
import insurancePolicies from "../../fixtures/insurance_policies.json";
import intakeSubmissions from "../../fixtures/intake_submissions.json";
import journalEntries from "../../fixtures/journal_entries.json";
import labPanels from "../../fixtures/lab_panels.json";
import manifestJson from "../../fixtures/manifest.json";
import mealPresets from "../../fixtures/meal_presets.json";
import measurements from "../../fixtures/measurements.json";
import measurementsDaily from "../../fixtures/measurements_daily.json";
import medicalExpenses from "../../fixtures/medical_expenses.json";
import members from "../../fixtures/members.json";
import metricRanges from "../../fixtures/metric_ranges.json";
import newbornLogs from "../../fixtures/newborn_logs.json";
import nutritionGoals from "../../fixtures/nutrition_goals.json";
import pregnancies from "../../fixtures/pregnancies.json";
import pregnancyLogs from "../../fixtures/pregnancy_logs.json";
import previewsJson from "../../fixtures/previews.json";
import records from "../../fixtures/records.json";
import relationships from "../../fixtures/relationships.json";
import sleepEntries from "../../fixtures/sleep_entries.json";
import socialHistories from "../../fixtures/social_histories.json";
import standTests from "../../fixtures/stand_tests.json";
import supplementIntakes from "../../fixtures/supplement_intakes.json";
import supplements from "../../fixtures/supplements.json";
import treatmentCycles from "../../fixtures/treatment_cycles.json";
import weightGoals from "../../fixtures/weight_goals.json";
import workoutGoals from "../../fixtures/workout_goals.json";
import workoutPlans from "../../fixtures/workout_plans.json";
import workoutRoutines from "../../fixtures/workout_routines.json";
import workouts from "../../fixtures/workouts.json";

export const FIXTURES = {
  hubs: hubs as unknown as DatasetRows["hubs"][],
  hub_data: hubData as unknown as DatasetRows["hub_data"][],
  record_explanations: recordExplanations as DatasetRows["record_explanations"][],
  members: members as DatasetRows["members"][],
  relationships: relationships as DatasetRows["relationships"][],
  records: records as DatasetRows["records"][],
  measurements: measurements as DatasetRows["measurements"][],
  metric_ranges: metricRanges as DatasetRows["metric_ranges"][],
  cycle_preferences: cyclePreferences as DatasetRows["cycle_preferences"][],
  doses: doses as DatasetRows["doses"][],
  episodes: episodes as DatasetRows["episodes"][],
  care_providers: careProviders as DatasetRows["care_providers"][],
  insurance_policies: insurancePolicies as DatasetRows["insurance_policies"][],
  insurance_claims: insuranceClaims as DatasetRows["insurance_claims"][],
  medical_expenses: medicalExpenses as DatasetRows["medical_expenses"][],
  newborn_logs: newbornLogs as DatasetRows["newborn_logs"][],
  genetic_variants: geneticVariants as DatasetRows["genetic_variants"][],
  treatment_cycles: treatmentCycles as DatasetRows["treatment_cycles"][],
  annotations: annotations as DatasetRows["annotations"][],
  assessments: assessments as DatasetRows["assessments"][],
  daily_checkins: dailyCheckins as DatasetRows["daily_checkins"][],
  stand_tests: standTests as DatasetRows["stand_tests"][],
  events: events as DatasetRows["events"][],
  documents: documents as DatasetRows["documents"][],
  collections: collections as DatasetRows["collections"][],
  lab_panels: labPanels as DatasetRows["lab_panels"][],
  supplements: supplements as DatasetRows["supplements"][],
  supplement_intakes: supplementIntakes as DatasetRows["supplement_intakes"][],
  cycle_logs: cycleLogs as DatasetRows["cycle_logs"][],
  workouts: workouts as DatasetRows["workouts"][],
  workout_routines: workoutRoutines as DatasetRows["workout_routines"][],
  workout_plans: workoutPlans as DatasetRows["workout_plans"][],
  sleep_entries: sleepEntries as DatasetRows["sleep_entries"][],
  food_entries: foodEntries as DatasetRows["food_entries"][],
  nutrition_goals: nutritionGoals as DatasetRows["nutrition_goals"][],
  meal_presets: mealPresets as DatasetRows["meal_presets"][],
  pregnancies: pregnancies as DatasetRows["pregnancies"][],
  pregnancy_logs: pregnancyLogs as DatasetRows["pregnancy_logs"][],
  immunizations: immunizations as DatasetRows["immunizations"][],
  journal_entries: journalEntries as DatasetRows["journal_entries"][],
  social_histories: socialHistories as DatasetRows["social_histories"][],
  intake_submissions: intakeSubmissions as DatasetRows["intake_submissions"][],
  weight_goals: weightGoals as DatasetRows["weight_goals"][],
  workout_goals: workoutGoals as DatasetRows["workout_goals"][],
  measurements_daily: measurementsDaily as DatasetRows["measurements_daily"][],
} satisfies { [K in DatasetKey]: DatasetRows[K][] };

export const FIXTURE_MANIFEST = manifestJson as unknown as ArchiveManifest;
export const FIXTURE_PREVIEWS = previewsJson as Record<string, PreviewEntry>;

/** The archive's own person (`is_self`) and their child — named for readable assertions. */
export const MAYA = FIXTURES.members[0].id;
export const THEO = FIXTURES.members[1].id;
