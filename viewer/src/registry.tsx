/**
 * Every page this viewer can show, and — just as importantly — the app pages it never will.
 *
 * One list drives four things, so they can't drift apart: the hash routes (`App.tsx`), which
 * of the live app's nav items actually render (`shell/Nav.tsx`), which datasets a section
 * needs (preloading + `coverage.ts`), and the honest "what's missing" answer stamped into
 * `viewer-manifest.json`.
 *
 * `element` is a FUNCTION returning the element, not a `React.lazy` / `import()`: the bundle
 * is one classic script (see `build/plugins.ts`), and a dynamic import fails the build.
 *
 * Sections receive whatever registry data they need as PROPS (see Overview's `sections`), so
 * a section only ever imports the *type* from here — never the module — and this file stays
 * the single direction of the dependency. (`About` is the one exception, and deliberately so:
 * it is the page ABOUT the registry, and reports what this build does and doesn't cover.)
 *
 * The order is the app's nav order, so `NotFound`'s list, the overview tiles and this file all
 * read the way the sidebar does.
 */
import type { ReactElement } from "react";
import { About } from "~/sections/About";
import { Allergies } from "~/sections/Allergies";
import { Assessments } from "~/sections/Assessments";
import { Calendar } from "~/sections/Calendar";
import { CareTeam } from "~/sections/CareTeam";
import { Cycle } from "~/sections/Cycle";
import type { DatasetKey } from "~/data/contract";
import {
  CollectionDetail,
  DocumentDetail,
  DocumentsIndex,
} from "~/sections/Documents";
import { Episodes } from "~/sections/Episodes";
import {
  ExerciseCardio,
  ExerciseClasses,
  ExerciseOverview,
  ExerciseSport,
  ExerciseStrength,
} from "~/sections/Exercise";
import { FamilyHistory } from "~/sections/FamilyHistory";
import { Genetics } from "~/sections/Genetics";
import { Growth } from "~/sections/Growth";
import { RecordExplanations } from "~/sections/RecordExplanations";
import { History } from "~/sections/History";
import { ConditionRedirect, HubsIndex, HubView } from "~/sections/Hubs";
import { Immunizations } from "~/sections/Immunizations";
import { Insurance } from "~/sections/Insurance";
import { Journal } from "~/sections/Journal";
import { LabPanelDetail, LabsIndex } from "~/sections/Labs";
import { MeasurementDetail, MeasurementsIndex } from "~/sections/Measurements";
import { Newborn } from "~/sections/Newborn";
import { Nutrition, NutritionTrends } from "~/sections/Nutrition";
import { Overview } from "~/sections/Overview";
import { People } from "~/sections/People";
import { Person } from "~/sections/Person";
import { Pregnancy } from "~/sections/Pregnancy";
import { Medications, Supplements } from "~/sections/Regimen";
import { Report, REPORT_DATASETS } from "~/sections/Report";
import { Screening } from "~/sections/Screening";
import { Sleep } from "~/sections/Sleep";
import { Treatments } from "~/sections/Treatments";

export interface SectionDef {
  /** Stable key, e.g. "measurements" — used by coverage and as the React route key. */
  id: string;
  /** Hash route path, e.g. "/measurements" or "/person/:id". "/" is the index route. */
  path: string;
  /** The web NAV route this section fulfils, when its own path differs (a hub child, a
   *  parameterised path). Nav maps an item to a section by `navRoute ?? path`. */
  navRoute?: string;
  label: string;
  /** Feature key gating it — the same key web's nav uses, so the export-time toggle
   *  snapshot (`ViewerContext`) hides the same things it hid in the app. `App.tsx` wraps
   *  every flagged section in `FlagGate`, so a hidden page says so instead of just
   *  vanishing from the menu. */
  flag?: string;
  /** Datasets this section renders. Drives `coverage.ts` (hand-synced, see
   *  `registry.test.ts`) and lets the shell preload what a route needs. */
  datasets: DatasetKey[];
  element: () => ReactElement;
}

export const SECTIONS: SectionDef[] = [
  {
    id: "overview",
    path: "/",
    // Web's Home is the live overview; offline, this archive's overview stands in for it.
    navRoute: "/",
    label: "Overview",
    datasets: ["members"],
    element: () => <Overview sections={SECTIONS} />,
  },
  {
    id: "people",
    path: "/people",
    label: "People",
    datasets: ["members", "relationships", "records", "documents", "lab_panels", "measurements_daily"],
    element: () => <People />,
  },
  {
    id: "person",
    path: "/person/:id",
    label: "Person",
    datasets: [
      "members",
      "records",
      "measurements_daily",
      "documents",
      "social_histories",
      "intake_submissions",
    ],
    element: () => <Person />,
  },

  // --- Track ---------------------------------------------------------------------------
  {
    id: "measurements",
    path: "/measurements",
    label: "Measurements",
    // Web's Measurements nav item carries no flag — the page is always available there, so
    // it is always available here too. The index reads only the DAY BUCKETS (exact counts and
    // a headline value without touching a reading); the readings belong to the detail page.
    datasets: ["measurements_daily", "stand_tests", "daily_checkins"],
    element: () => <MeasurementsIndex />,
  },
  {
    id: "measurement",
    path: "/measurements/:metric",
    label: "Metric",
    // The last four feed the regimen overlay lane strip under the chart.
    datasets: [
      "measurements",
      "measurements_daily",
      "metric_ranges",
      "annotations",
      "weight_goals",
      "supplements",
      "supplement_intakes",
      "doses",
      "episodes",
    ],
    element: () => <MeasurementDetail />,
  },
  {
    id: "assessments",
    path: "/assessments",
    label: "Assessments",
    flag: "assessments",
    datasets: ["assessments"],
    element: () => <Assessments />,
  },
  {
    id: "episodes",
    path: "/episodes",
    label: "Episodes",
    flag: "episodes",
    datasets: ["episodes"],
    element: () => <Episodes />,
  },
  {
    id: "sleep",
    path: "/sleep",
    label: "Sleep",
    flag: "sleep",
    // `measurements` is the per-night sensor read, loaded only for the night a reader opens.
    datasets: ["sleep_entries", "measurements", "supplements", "supplement_intakes", "doses", "episodes"],
    element: () => <Sleep />,
  },
  {
    id: "journal",
    path: "/journal",
    label: "Journal",
    flag: "journal",
    datasets: ["journal_entries", "records"],
    element: () => <Journal />,
  },
  {
    id: "nutrition",
    path: "/nutrition",
    label: "Nutrition",
    flag: "nutrition",
    datasets: ["food_entries", "nutrition_goals", "meal_presets"],
    element: () => <Nutrition />,
  },
  {
    id: "nutrition_trends",
    path: "/nutrition/trends",
    label: "Nutrition trends",
    flag: "nutrition",
    datasets: ["food_entries", "nutrition_goals"],
    element: () => <NutritionTrends />,
  },
  {
    id: "medications",
    path: "/medications",
    label: "Medications",
    flag: "medications",
    datasets: ["supplements", "supplement_intakes", "doses"],
    element: () => <Medications />,
  },
  {
    id: "supplements",
    path: "/supplements",
    label: "Supplements",
    flag: "supplements",
    datasets: ["supplements", "supplement_intakes", "doses"],
    element: () => <Supplements />,
  },
  {
    id: "exercise",
    path: "/exercise",
    label: "Exercise",
    flag: "exercise",
    datasets: ["workouts", "workout_goals", "workout_plans", "workout_routines"],
    element: () => <ExerciseOverview />,
  },
  {
    id: "exercise_strength",
    path: "/exercise/strength",
    label: "Strength",
    flag: "exercise",
    datasets: ["workouts", "workout_routines"],
    element: () => <ExerciseStrength />,
  },
  {
    id: "exercise_cardio",
    path: "/exercise/cardio",
    label: "Cardio",
    flag: "exercise",
    datasets: ["workouts"],
    element: () => <ExerciseCardio />,
  },
  {
    id: "exercise_classes",
    path: "/exercise/classes",
    label: "Classes",
    flag: "exercise_classes",
    datasets: ["workouts"],
    element: () => <ExerciseClasses />,
  },
  {
    id: "exercise_sport",
    path: "/exercise/sport",
    label: "Sport & other",
    flag: "exercise",
    datasets: ["workouts"],
    element: () => <ExerciseSport />,
  },
  {
    id: "treatments",
    path: "/treatments",
    label: "Treatment cycles",
    flag: "treatments",
    datasets: ["treatment_cycles"],
    element: () => <Treatments />,
  },
  {
    id: "cycle",
    path: "/cycle",
    label: "Cycle",
    flag: "cycle",
    // Pregnancies are read to suspend predictions, exactly as the app does.
    datasets: ["cycle_logs", "cycle_preferences", "pregnancies"],
    element: () => <Cycle />,
  },
  {
    id: "growth",
    path: "/growth",
    label: "Growth",
    flag: "growth",
    datasets: ["measurements_daily", "members"],
    element: () => <Growth />,
  },
  {
    id: "pregnancy",
    path: "/pregnancy",
    label: "Pregnancy",
    flag: "pregnancy",
    datasets: ["pregnancies", "pregnancy_logs"],
    element: () => <Pregnancy />,
  },
  {
    id: "newborn",
    path: "/newborn",
    label: "Newborn",
    flag: "newborn",
    datasets: ["newborn_logs"],
    element: () => <Newborn />,
  },

  // --- Records -------------------------------------------------------------------------
  {
    id: "history",
    path: "/history",
    label: "Medical history",
    datasets: ["records", "events", "immunizations", "pregnancies", "episodes", "documents", "collections"],
    element: () => <History />,
  },
  {
    id: "hubs",
    path: "/hubs",
    label: "Condition hubs",
    flag: "condition_hubs",
    datasets: ["hub_data", "hubs"],
    element: () => <HubsIndex />,
  },
  {
    id: "hub",
    path: "/hubs/:hubId",
    label: "Hub",
    flag: "condition_hubs",
    datasets: ["hub_data", "members"],
    element: () => <HubView />,
  },
  {
    id: "condition",
    // The app's pre-hubs address for a hub — the RECORD it is about. Kept for old shortcuts.
    path: "/condition/:id",
    label: "Condition",
    flag: "condition_hubs",
    datasets: ["hub_data"],
    element: () => <ConditionRedirect />,
  },
  {
    id: "documents",
    path: "/documents",
    label: "Documents",
    flag: "documents",
    datasets: ["documents", "collections", "records"],
    element: () => <DocumentsIndex />,
  },
  {
    id: "document",
    path: "/documents/:id",
    label: "Document",
    flag: "documents",
    datasets: ["documents", "records"],
    element: () => <DocumentDetail />,
  },
  {
    id: "collection",
    path: "/collections/:id",
    label: "Study",
    flag: "documents",
    datasets: ["documents", "collections", "records"],
    element: () => <CollectionDetail />,
  },
  {
    id: "labs",
    path: "/labs",
    label: "Lab results",
    flag: "labs",
    datasets: ["lab_panels"],
    element: () => <LabsIndex />,
  },
  {
    id: "lab_panel",
    path: "/labs/:panelId",
    label: "Lab panel",
    flag: "labs",
    datasets: ["lab_panels", "supplements", "supplement_intakes", "doses", "episodes"],
    element: () => <LabPanelDetail />,
  },
  {
    id: "immunizations",
    path: "/immunizations",
    label: "Immunisations",
    flag: "immunizations",
    datasets: ["immunizations", "members"],
    element: () => <Immunizations />,
  },
  {
    id: "screening",
    path: "/screening",
    label: "Screening",
    flag: "screening",
    datasets: ["members", "events", "records", "relationships"],
    element: () => <Screening />,
  },
  {
    id: "care_team",
    path: "/care-team",
    label: "Care team",
    flag: "care_team",
    datasets: ["care_providers", "records"],
    element: () => <CareTeam />,
  },
  {
    id: "insurance",
    path: "/insurance",
    label: "Insurance",
    flag: "insurance",
    // `documents` only to link a claim's or expense's attached file that the archive carries.
    datasets: ["insurance_policies", "insurance_claims", "medical_expenses", "documents"],
    element: () => <Insurance />,
  },
  {
    id: "allergies",
    path: "/allergies",
    label: "Allergies",
    datasets: ["records"],
    element: () => <Allergies />,
  },
  {
    id: "family_history",
    path: "/family-history",
    label: "Family history",
    flag: "family_history",
    datasets: ["records", "relationships", "members"],
    element: () => <FamilyHistory />,
  },
  {
    id: "genetics",
    path: "/genetics",
    label: "Genetics",
    flag: "genetics",
    datasets: ["genetic_variants"],
    element: () => <Genetics />,
  },

  // --- Schedule + Data -----------------------------------------------------------------
  {
    id: "calendar",
    path: "/calendar",
    label: "Calendar",
    datasets: ["events", "records"],
    element: () => <Calendar />,
  },
  {
    id: "report",
    path: "/report",
    // Web's nav calls this "Reports" (`/reports`, the builder); offline there is one report,
    // built on the page itself, so the address is singular and the nav item maps onto it.
    navRoute: "/reports",
    label: "Report",
    flag: "reports",
    datasets: [...REPORT_DATASETS],
    element: () => <Report />,
  },
  { id: "record_explanations", path: "/record-explanations", label: "Saved explanations",
    datasets: ["record_explanations", "members", "records", "documents", "lab_panels", "supplements"],
    element: () => <RecordExplanations /> },
  {
    id: "about",
    path: "/about",
    label: "About this archive",
    // The one page that renders the ARCHIVE ITSELF (the manifest delivered in boot) rather
    // than any dataset — hence no datasets, which `registry.test.ts` pins as deliberate.
    datasets: [],
    element: () => <About />,
  },
];

/**
 * Web nav routes this viewer will NEVER have a section for, each with the reason a person
 * would accept.
 *
 * Together with `SECTIONS` this must classify EVERY route in web's `NAV_GROUPS` — a nav item
 * in neither is unclassified, and `registry.test.ts` fails on one, so the exporter's "what
 * this viewer omits" answer can never quietly go stale.
 *
 * Keys with a nav `flag` are mirrored into `COVERAGE.features_na` (hand-synced; the
 * registry test enforces it) so the exporter can tell the user what the viewer omits.
 */
export const NAV_NA: Record<string, string> = {
  "/assistant": "requires the live AI backend",
  "/caregiver": "a shared-care view over live accounts, which an archive doesn't carry",
  "/reminders": "reminders are scheduled and delivered by the server",
  "/notifications": "server-delivered alerts; there is nothing to deliver offline",
  "/connections": "links between live accounts",
  "/sharing": "grants other people access to the live app; this archive is already a copy",
  "/users": "logins belong to the account, not to the exported data",
  "/integrations": "connects to live third-party services",
  "/import-data": "the viewer is read-only — import into the app instead",
  "/your-data": "the export and backup tools; this archive IS their output",
  "/year-review": "a generated annual story, assembled live rather than exported",
  "/data-quality": "server-computed data-quality checks",
  "/settings": "account settings live in the app",
  "/audit": "the activity log is server-side and deliberately not exported",
  "/help": "the help centre ships with the app (and is online)",
  "/support": "opens tickets with the operator — needs the live service",
  "/inbox": "forwarding addresses, processor consent and transient mail staging are never exported",
  "/travel": "catalog-driven; travel vaccines appear under Immunisations",
  "/intimacy": "intimacy days are inside the Cycle section of this archive, which is hidden when Cycle is switched off; adding entries needs the live app",
};

/**
 * Feature keys that are NOT a nav route but still exist in the app's feature registry
 * (`web/src/lib/features.ts` HIDEABLE_FEATURES, plus the operator-only header assists), each
 * with why the viewer has nothing for it. Mirrored into `COVERAGE.features_na` alongside the
 * flagged {@link NAV_NA} routes, so every flag key the app knows is classified one way or the
 * other.
 */
export const FEATURES_NA: Record<string, string> = {
  voice: "the voice assist is a live AI feature, not a page",
};

/**
 * Overview's count tiles: the human label for each archive resource, and which section is that
 * data's HOME.
 *
 * A dataset is usually rendered by several sections (records show up on five), so "the first
 * section that lists it" would send a reader somewhere arbitrary — the medications count would
 * open the People page. This map is the curated answer, and `registry.test.ts` fails if a
 * resource is missing one or names a section that isn't here.
 */
export const DATASET_TILES: Record<string, { label: string; section?: string }> = {
  hubs: { label: "Hubs", section: "hubs" },
  record_explanations: { label: "Saved explanations", section: "record_explanations" },
  members: { label: "People", section: "people" },
  relationships: { label: "Relationships", section: "people" },
  records: { label: "Records", section: "history" },
  measurements: { label: "Readings", section: "measurements" },
  metric_ranges: { label: "Reference ranges", section: "measurements" },
  cycle_preferences: { label: "Cycle settings", section: "cycle" },
  doses: { label: "One-off doses", section: "medications" },
  episodes: { label: "Episodes", section: "episodes" },
  care_providers: { label: "Care providers", section: "care_team" },
  insurance_policies: { label: "Insurance policies", section: "insurance" },
  insurance_claims: { label: "Insurance claims", section: "insurance" },
  medical_expenses: { label: "Medical expenses", section: "insurance" },
  newborn_logs: { label: "Newborn log", section: "newborn" },
  genetic_variants: { label: "Genetic variants", section: "genetics" },
  treatment_cycles: { label: "Treatment cycles", section: "treatments" },
  annotations: { label: "Chart notes", section: "measurements" },
  assessments: { label: "Assessments", section: "assessments" },
  daily_checkins: { label: "Daily check-ins", section: "measurements" },
  stand_tests: { label: "Stand tests", section: "measurements" },
  events: { label: "Calendar events", section: "calendar" },
  documents: { label: "Documents", section: "documents" },
  collections: { label: "Studies", section: "documents" },
  lab_panels: { label: "Lab panels", section: "labs" },
  supplements: { label: "Medications & supplements", section: "medications" },
  supplement_intakes: { label: "Doses taken or skipped", section: "medications" },
  cycle_logs: { label: "Cycle days", section: "cycle" },
  workouts: { label: "Workouts", section: "exercise" },
  workout_routines: { label: "Routines", section: "exercise_strength" },
  workout_plans: { label: "Training plans", section: "exercise" },
  sleep_entries: { label: "Nights of sleep", section: "sleep" },
  food_entries: { label: "Food entries", section: "nutrition" },
  nutrition_goals: { label: "Nutrition targets", section: "nutrition" },
  meal_presets: { label: "Saved meals", section: "nutrition" },
  pregnancies: { label: "Pregnancies", section: "pregnancy" },
  pregnancy_logs: { label: "Pregnancy logs", section: "pregnancy" },
  immunizations: { label: "Immunisations", section: "immunizations" },
  journal_entries: { label: "Journal entries", section: "journal" },
  social_histories: { label: "Lifestyle", section: "people" },
  intake_submissions: { label: "Questionnaires", section: "people" },
  weight_goals: { label: "Weight goals", section: "measurements" },
  workout_goals: { label: "Exercise targets", section: "exercise" },
  // Not a dataset — the manifest counts exported profile photos alongside them.
  photos: { label: "Photos", section: "people" },
};

/** The section fulfilling a web nav route, if this build has one. */
export function sectionForRoute(route: string, sections = SECTIONS): SectionDef | undefined {
  return sections.find((s) => (s.navRoute ?? s.path) === route);
}

/** The section that renders a dataset, if any — the fallback behind `DATASET_TILES`. */
export function sectionForDataset(key: string, sections = SECTIONS): SectionDef | undefined {
  return sections.find((s) => (s.datasets as string[]).includes(key));
}

/**
 * Where an Overview count tile links, and what it is called.
 *
 * `sections` is the set a tile may point AT (Overview passes the ones with a fixed address
 * other than its own), so a tile never links to a parameterised route or back to the page the
 * reader is on. Falls back to the section that renders the dataset, then to no link at all.
 */
export function tileFor(
  key: string,
  sections: SectionDef[],
): { label: string; section?: SectionDef } {
  const tile = DATASET_TILES[key];
  const named = tile?.section ? sections.find((s) => s.id === tile.section) : undefined;
  return {
    label: tile?.label ?? key,
    section: named ?? sectionForDataset(key, sections),
  };
}
