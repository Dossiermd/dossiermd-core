import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { Decorator } from "@storybook/react";
import { useState } from "react";
import { createMemoryRouter, RouterProvider, MemoryRouter, Route, Routes } from "react-router-dom";
import { Toaster } from "sonner";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { api, sessionEpoch } from "@/lib/api";
import { bootstrapCapability, dropCapability, type CapabilitySnapshot } from "@/bootstrap/capability";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { LeaveFamilyResultProvider } from "@/providers/LeaveFamilyResultProvider";
import type {
  CalendarEvent,
  Connection,
  CycleLog,
  DocumentMeta,
  FoodEntry,
  Immunization,
  LabPanel,
  Measurement,
  MedicalRecord,
  Me,
  Member,
  Pregnancy,
  Supplement,
  TravelCatalog,
  TreeResponse,
  Unit,
  WorkoutSession,
} from "@/lib/types";
import type { NewbornLogItem } from "@/lib/newborn";
import type { TreatmentCycleItem } from "@/lib/treatment";
import type { Schemas } from "@/lib/schema";
import { emptyNutrients } from "@/lib/nutrition";
import { addDaysIso, today } from "@/lib/utils";

// Shared decorator for PAGE / connected-component stories. Pages depend on TanStack Query,
// react-router, and the Auth/Unit context, so a bare render would crash. This wraps a story
// in all four — with MOCK context values and a SEEDED query cache (no network) — so a page
// renders with fixture data. Crucially this is plain runtime code, so it works identically
// in the Storybook build AND the jsdom portable-stories test (src/stories.test.tsx); no
// test-only module mocking is involved.

export const demoUnit: Unit = {
  id: "fam_demo",
  name: "Doe family",
  is_personal: false,
  role: "owner",
};

// Explicit story policy; missing server data never inherits these fixture permissions.
export const demoFeatureFlags = {
  exercise: true, exercise_classes: true, nutrition: true, supplements: true, medications: true,
  sleep: true, journal: true, cycle: true, intimacy_log: true, pregnancy: true, immunizations: true,
  growth: true, labs: true, lab_extraction: true, episodes: true, condition_hubs: true,
  trigger_finder: true, care_team: true, caregiver: true, newborn: true, data_quality: true,
  assessments: true, measurements: true, documents: true, imaging_viewer: true, family_history: true,
  connections: true, reports: true, support: true, voice: true,
  genetics: true, insurance: true,
};

export const demoMe: Me = {
  id: "usr_1",
  email: "jane@example.com",
  email_status: "verified",
  pending_email: null,
  display_name: "Jane Doe",
  is_superuser: false,
  is_demo: false,
  country: "US",
  timezone: null,
  temperature_unit: null,
  unit_system: null,
  hidden_features: [],
  favorite_hubs: [],
  disclaimer_acknowledged_at: "2026-01-01T00:00:00Z",
  onboarding: { welcome: "done" },
  units: [demoUnit],
};

const member = (id: string, name: string, over: Partial<Member> = {}): Member => ({
  id,
  display_name: name,
  relationship_label: null,
  sex: null,
  birth_year: null,
  birth_date: null,
  is_deceased: false,
  deceased_on: null,
  deceased_on_approximate: false,
  blood_type: null,
  is_self: false,
  user_id: null,
  has_photo: false,
  linked_unit_name: null,
  ...over,
});

export const demoMembers: Member[] = [
  member("mem_self", "Jane Doe", {
    is_self: true,
    user_id: "usr_1",
    sex: "female",
    birth_year: 1990,
    birth_date: "1990-03-22",
  }),
  member("mem_partner", "John Doe", { relationship_label: "Partner", sex: "male", birth_year: 1988 }),
  member("mem_child", "Robin Doe", {
    relationship_label: "Child",
    sex: "female",
    birth_year: 2018,
    birth_date: "2018-05-10",
  }),
];

// A weight series for mem_self (newest first), for populated Measurements/person-page stories.
export const demoMeasurements: Measurement[] = [0, 1, 2, 4, 7, 14].map((daysAgo, i) => ({
  id: `meas_${i}`,
  member_id: "mem_self",
  metric_type: "weight",
  custom_metric: null,
  measured_at: `${addDaysIso(today(), -daysAgo)}T08:00:00Z`,
  value: 71.5 + i * 0.3,
  value2: null,
  unit: "kg",
  notes: null,
  source: "manual",
}));

// One upcoming appointment for mem_self, for populated Schedule/Dashboard stories. Dated
// relative to today so it always lands in the "Upcoming" bucket.
export const demoEvents: CalendarEvent[] = [
  {
    id: "evt_appt",
    member_id: "mem_self",
    record_id: null,
    event_type: "appointment",
    scheduled_for: addDaysIso(today(), 5),
    scheduled_time: "09:30",
    status: "scheduled",
    completed_on: null,
    recurrence_interval: null,
    recurrence_unit: null,
    recurrence_weekdays: null,
    recurrence_until: null,
    recurrence_count: null,
    reminder_days_before: 1,
    title: "Cardiology check-up",
    notes: null,
    location: "City Clinic",
    metric_type: null,
    custom_metric: null,
    questionnaire_key: null,
    created_at: `${today()}T00:00:00Z`,
  },
];

// A hereditary condition + an allergy for mem_self, for populated Person/records/allergies/
// history stories.
export const demoRecords: MedicalRecord[] = [
  {
    id: "rec_condition",
    member_id: "mem_self",
    record_type: "condition",
    date_precision: "day",
    occurred_year: null,
    occurred_on: addDaysIso(today(), -400),
    occurred_on_approximate: false,
    ended_on: null,
    title: "Type 2 diabetes",
    body: "Diagnosed after routine bloods.",
    exclude_from_processing: false,
    is_hereditary: true,
    inheritance_pattern: "multifactorial",
    code_system: "icd10",
    code: "E11",
    code_display: "Type 2 diabetes mellitus",
    details: null,
  },
  {
    id: "rec_allergy",
    member_id: "mem_self",
    record_type: "allergy",
    date_precision: "day",
    occurred_year: null,
    occurred_on: addDaysIso(today(), -1000),
    occurred_on_approximate: true,
    ended_on: null,
    title: "Penicillin",
    body: null,
    exclude_from_processing: false,
    is_hereditary: false,
    inheritance_pattern: null,
    code_system: null,
    code: null,
    code_display: null,
    details: { reaction: "Rash", severity: "moderate" },
  },
];

// One parsed lab report for mem_self, for populated Documents/Person stories.
export const demoDocuments: DocumentMeta[] = [
  {
    id: "doc_1",
    member_id: "mem_self",
    collection_id: null,
    filename: "Lab report 2026.pdf",
    content_type: "application/pdf",
    size_bytes: 240_000,
    document_type: "lab_report",
    document_date: addDaysIso(today(), -30),
    exclude_from_processing: false,
    parse_status: "parsed",
    extracted_count: 3,
    // An unknown scan status is unavailable now: a demo file must be clean and present to open or share.
    scan_status: "clean",
    file_available: true,
    created_at: `${today()}T00:00:00Z`,
    linked_record_ids: [],
    tags: [],
  },
];

// A daily Vitamin D regimen for mem_self, for populated Supplements stories.
export const demoSupplements: Supplement[] = [
  {
    id: "supp_1",
    member_id: "mem_self",
    active: true,
    frequency: "daily",
    is_course: false,
    course_complete: false,
    days_remaining: null,
    started_on: addDaysIso(today(), -60),
    ended_on: null,
    name: "Vitamin D3",
    brand: "Nordic Naturals",
    dose: 1000,
    dose_unit: "IU",
    form: "capsule",
    timing: "morning",
    intake_timing: "with_food",
    kind: "supplement",
    route: null,
    prescriber: null,
    source_url: null,
    notes: null,
    storage: null,
    nutrients: {},
    supplement_class: "vitamin",
    code_system: null,
    unii_code: null,
    unii_display: null,
    exclude_from_processing: false,
    taken_today: false,
    doses_today: 0,
    target_per_day: 1,
    adherence_30d: 0.8,
    reminder_event_id: null,
    reminder_times: [],
  },
];

// A breakfast diary entry for mem_self today, for populated Nutrition stories.
export const demoFoodEntries: FoodEntry[] = [
  {
    id: "food_1",
    member_id: "mem_self",
    logged_on: today(),
    meal: "breakfast",
    name: "Oatmeal with berries",
    brand: null,
    quantity: 1,
    serving_unit: "bowl",
    nutrients: { ...emptyNutrients(), calories: 320, protein_g: 12, carbs_g: 54, fat_g: 6, fiber_g: 8 },
  },
];

// A lipid panel (one normal + one high result) for mem_self, for populated Labs stories.
export const demoLabPanels: LabPanel[] = [
  {
    id: "panel_1",
    member_id: "mem_self",
    document_id: null,
    panel_type: "lipid_panel",
    panel_name: "Lipid panel",
    collected_on: addDaysIso(today(), -20),
    fasting: true,
    source: "lab_import",
    lab_name: "City Lab",
    notes: null,
    exclude_from_processing: false,
    results: [
      { id: "res_1", analyte: "Total cholesterol", value: 190, value_text: null, unit: "mg/dL", ref_low: 0, ref_high: 200, ref_text: null, flag: "normal", notes: null },
      { id: "res_2", analyte: "LDL", value: 130, value_text: null, unit: "mg/dL", ref_low: 0, ref_high: 100, ref_text: null, flag: "high", notes: null },
    ],
    created_at: `${today()}T00:00:00Z`,
  },
];

// A completed strength session for mem_self today, for populated Exercise stories.
export const demoWorkouts: WorkoutSession[] = [
  {
    id: "wk_1",
    member_id: "mem_self",
    performed_on: today(),
    activity_type: "strength_training",
    status: "completed",
    started_at: null,
    ended_at: null,
    source: "manual",
    position: 0,
    title: "Push day",
    notes: null,
    exercises: [
      {
        id: "we_1",
        catalog_item_id: null,
        name: "Bench press",
        measurement_type: "weight_reps",
        superset_group: null,
        rest_seconds: 90,
        note: null,
        sets: [
          { id: "ws_1", set_type: "working", completed: true, weight: 60, reps: 8, distance_m: null, duration_seconds: null, rpe: 8, rir: 2, note: null },
          { id: "ws_2", set_type: "working", completed: true, weight: 62.5, reps: 6, distance_m: null, duration_seconds: null, rpe: 9, rir: 1, note: null },
        ],
      },
    ],
  },
];

// The family tree (self + partner + child), for a populated People/Person tree graph.
export const demoTree: TreeResponse = {
  root_member_id: "mem_self",
  nodes: [
    { ...demoMembers[0], degree: 0, generation: 0, relation: null },
    { ...demoMembers[1], degree: null, generation: 0, relation: "Partner" },
    { ...demoMembers[2], degree: 1, generation: 1, relation: "Daughter" },
  ],
  edges: [
    { from_member_id: "mem_self", to_member_id: "mem_partner", relation_type: "partner" },
    { from_member_id: "mem_self", to_member_id: "mem_child", relation_type: "parent" },
    { from_member_id: "mem_partner", to_member_id: "mem_child", relation_type: "parent" },
  ],
};

// A nursing + a nappy log for the child today, for populated Newborn stories.
export const demoNewbornLogs: NewbornLogItem[] = [
  { id: "nb_1", member_id: "mem_child", kind: "nursing", started_at: `${today()}T07:00:00Z`, ended_at: `${today()}T07:20:00Z`, side: "left", volume_ml: null, diaper: null, notes: null },
  { id: "nb_2", member_id: "mem_child", kind: "diaper", started_at: `${today()}T08:00:00Z`, ended_at: null, side: null, volume_ml: null, diaper: "wet", notes: null },
];

// An active treatment cycle for mem_self, for populated Treatments stories.
export const demoTreatmentCycles: TreatmentCycleItem[] = [
  {
    id: "tc_1",
    member_id: "mem_self",
    started_on: addDaysIso(today(), -14),
    cycle_length_days: 21,
    cycles_planned: 6,
    status: "active",
    regimen: "FOLFOX",
    notes: null,
    exclude_from_processing: false,
    reminders_event_id: null,
  },
  // Mid-course with reminders already armed — the state that used to be unrenderable
  // (the bell was a fire-and-forget button with no on/off state) and that the audit's T1
  // reproduction ran on: 116 days into 14-day cycles.
  {
    id: "tc_2",
    member_id: "mem_self",
    started_on: addDaysIso(today(), -116),
    cycle_length_days: 14,
    cycles_planned: 12,
    status: "active",
    regimen: "R-CHOP",
    notes: "Port-a-cath right chest.",
    exclude_from_processing: false,
    reminders_event_id: "evt_tc_2",
  },
  // A finished course: it must still be reachable, collapsed under "Finished".
  {
    id: "tc_3",
    member_id: "mem_self",
    started_on: addDaysIso(today(), -400),
    cycle_length_days: 28,
    cycles_planned: 4,
    status: "completed",
    regimen: "Denosumab",
    notes: null,
    exclude_from_processing: true,
    reminders_event_id: null,
  },
];

// A couple of recent cycle-tracking logs for mem_self, for populated Cycle stories.
export const demoCycleLogs: CycleLog[] = [
  {
    id: "cl_1",
    member_id: "mem_self",
    logged_on: addDaysIso(today(), -2),
    flow: "medium",
    symptoms: ["cramps"],
    exclude_from_processing: false,
    updated_at: `${addDaysIso(today(), -2)}T08:00:00Z`,
  },
  {
    id: "cl_2",
    member_id: "mem_self",
    logged_on: addDaysIso(today(), -1),
    flow: "light",
    symptoms: [],
    exclude_from_processing: false,
    updated_at: `${addDaysIso(today(), -1)}T08:00:00Z`,
  },
];

// An MMR immunization for the child, for populated Immunizations stories.
export const demoImmunizations: Immunization[] = [
  { id: "imm_1", member_id: "mem_child", vaccine_code: "MMR", dose_number: 1, given_on: addDaysIso(today(), -200), provider: "City Clinic", site: "left arm", lot: null, notes: null },
];

// A pathogenic BRCA1 variant for mem_self, for populated Genetics stories.
export const demoGeneticVariants: Schemas["GeneticVariantOut"][] = [
  {
    id: "gv_1",
    member_id: "mem_self",
    gene: "BRCA1",
    variant: "c.68_69del",
    zygosity: "heterozygous",
    classification: "pathogenic",
    condition: "Hereditary breast and ovarian cancer",
    lab: "City Genetics",
    tested_on: addDaysIso(today(), -300),
    exclude_from_processing: false,
    notes: null,
    created_at: `${today()}T00:00:00Z`,
  },
];

// An active pregnancy for mem_self (~17 weeks along), for populated Pregnancy stories.
export const demoPregnancies: Pregnancy[] = [
  {
    id: "preg_1",
    member_id: "mem_self",
    active: true,
    started_on: addDaysIso(today(), -120),
    last_period_date: addDaysIso(today(), -120),
    due_date: addDaysIso(today(), 160),
    ended_on: null,
    exclude_from_processing: false,
    notes: null,
  },
];

// One pending incoming connection request, for a populated ConnectionReview/Connections story.
export const demoConnections: Connection[] = [
  {
    id: "con_1",
    direction: "incoming",
    other_family_id: "fam_other",
    other_family_name: "Smith family",
    relationship_label: "Cousin",
    status: "pending",
    created_at: `${today()}T00:00:00Z`,
  },
];

// A minimal travel-health catalog (one destination), for populated Travel stories.
export const demoTravelCatalog: TravelCatalog = {
  disclaimer: "General guidance, not medical advice — confirm with a travel clinic.",
  destinations: [
    {
      key: "thailand",
      name: "Thailand",
      region: "Southeast Asia",
      vaccines: [
        { code: "hep_a", name: "Hepatitis A", requirement: "recommended", note: "" },
        { code: "typhoid", name: "Typhoid", requirement: "recommended", note: "" },
      ],
      medications: [{ name: "Atovaquone-proguanil", category: "malaria", note: "For rural areas." }],
      advice: ["Use insect repellent.", "Drink bottled water."],
    },
  ],
};

const noop = async () => {};
const authValue = (user: Me | null) => ({
  user,
  loading: false,
  sessionUnverified: false,
  login: async () => null,
  completeTwofa: noop,
  loginWithPasskey: noop,
  logout: () => {},
  refreshUser: noop,
  saveSettingsProfile: (patch: Parameters<typeof api.updateProfile>[0]) => api.updateProfile(patch),
});

const unitValue = {
  units: [demoUnit],
  activeUnit: demoUnit,
  setActiveUnitId: () => {},
};

/**
 * Shared parameters for PAGE stories. Pages render in isolation here, WITHOUT the AppShell
 * that normally provides the <main> landmark + the h1 + the nav — so the page-/document-level
 * axe rules (which assume a whole page) mis-fire. We relax exactly those and keep every
 * control-level check (button-name, label, image-alt, link-name, aria-*) fully enforced, so a
 * real accessibility bug in a page still fails. Spread into a page story's meta.parameters.
 */
export const pageParameters = {
  layout: "fullscreen" as const,
  a11y: {
    rules: {
      // Shell-level rules — the page renders without the AppShell that provides <main>/h1/nav.
      "landmark-one-main": { enabled: false }, // <main> lives in AppShell, not the page body
      "landmark-unique": { enabled: false },
      "landmark-no-duplicate-banner": { enabled: false },
      "page-has-heading-one": { enabled: false }, // the h1 is in the shell header
      "heading-order": { enabled: false }, // isolated page may start below h1
      "duplicate-id": { enabled: false },
      "duplicate-id-aria": { enabled: false },
      // NOTE: the control-NAME rules (label / select-name / aria-input-field-name) are NOT relaxed —
      // the page-a11y audit fixed the few unlabeled controls the harness found (a hidden photo/zip
      // file input, the Measurements-table filter selects), so pages now enforce them like everything
      // else. Keep it that way: a new page story that trips one means a genuinely unlabelled control.
    },
  },
};

/**
 * Decorator factory. `seed` pre-populates the query cache (keyed exactly as the page's
 * useQuery calls); `user` overrides the signed-in account (pass `null` for pre-auth pages
 * like Login/Register). `route` sets the initial MemoryRouter entry. For a page that reads a
 * route param via useParams(), set `routePath` to the route pattern (e.g. "/people/:memberId")
 * and `route` to a matching URL (e.g. "/people/mem_self") — the story is then mounted through a
 * matching <Route> so useParams() resolves. The demo family id is "fam_demo" and demoMembers[0]
 * is "mem_self".
 *
 * A `route` carrying a mailed capability (`/gift#token=…`) is
 * captured exactly as the module entry does (a retired `?token=`/path link lands refused): the story mounts at the tokenless
 * landing with a synthetic, immediately-ready handle, and `seed` receives the owner's
 * snapshot so it can key data with `capabilityKey(cap, …)`.
 */
export function withApp(
  seed?: (qc: QueryClient, cap?: CapabilitySnapshot) => void,
  opts: { user?: Me | null; route?: string; routePath?: string; dataRouter?: boolean } = {},
): Decorator {
  return function AppDecorator(Story) {
    const [landing] = useState(() => {
      dropCapability(); // a story never inherits the previous story's opened link
      if (!opts.route) return null;
      const url = new URL(opts.route, "https://story.test");
      let cleanPath = opts.route;
      const owner = bootstrapCapability(
        { pathname: url.pathname, search: url.search, hash: url.hash },
        (_state, _unused, path) => { cleanPath = path; },
        async () => ({ handle: "story-handle", expires_at: "2099-01-01T00:00:00Z" }),
      );
      return { cleanPath, cap: owner?.snapshot() };
    });
    const route = landing?.cleanPath ?? opts.route ?? "/";
    const [qc] = useState(() => {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
      seed?.(client, landing?.cap);
      const owner = "user" in opts ? opts.user : demoMe;
      if (owner) client.setQueryData(["feature-flags", owner.id, sessionEpoch(), demoUnit.id],
        client.getQueryData(["feature-flags"]) ?? demoFeatureFlags);
      return client;
    });
    const user = "user" in opts ? (opts.user ?? null) : demoMe;
    const providers = (story: React.ReactNode) => (
      <AuthContext.Provider value={authValue(user)}>
        <UnitContext.Provider value={unitValue}>
          <FeatureFlagProvider><LeaveFamilyResultProvider>{story}</LeaveFamilyResultProvider></FeatureFlagProvider>
          <Toaster />
        </UnitContext.Provider>
      </AuthContext.Provider>
    );
    const [router] = useState(() => opts.dataRouter ? createMemoryRouter([
      { path: opts.routePath ?? "*", element: providers(<Story />) },
    ], { initialEntries: [route] }) : null);
    return <QueryClientProvider client={qc}>
      {router ? <RouterProvider router={router} /> : <MemoryRouter initialEntries={[route]}>
        {providers(opts.routePath ? <Routes><Route path={opts.routePath} element={<Story />} /></Routes> : <Story />)}
      </MemoryRouter>}
    </QueryClientProvider>;
  };
}
