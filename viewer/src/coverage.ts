/**
 * What this viewer build can actually show — the honest, machine-readable answer to "is
 * everything in my archive visible here?".
 *
 * This file is HAND-SYNCED with `src/registry.tsx` (a section registers → its datasets and
 * flag land here), because the build reads THIS module — see `build/plugins.ts` →
 * `emitViewerManifest` — and stamps it into `viewer-manifest.json`, so the exporter can
 * cross-check the datasets it wrote against the datasets the viewer renders and tell the
 * user about anything the viewer cannot display. `src/registry.test.ts` is what makes the
 * hand-sync safe: it fails the moment the two disagree.
 *
 * Since every dataset gained a section, `datasets` is EVERY archive dataset and
 * `datasets_excluded` is empty: there is no longer any part of an export the viewer refuses
 * to render. Keep it that way — a new dataset in `app/export/portable.py` `_DATA_KEYS` must
 * arrive with the page that shows it, or with a reason here.
 *
 * Keep this module DEPENDENCY-FREE: `vite.config.ts` imports it at build time, so any import
 * added here would be pulled into the config graph.
 */
export const COVERAGE = {
  /** Archive dataset keys a SECTION renders (a dataset counts as covered when a page
   *  actually displays it — search reading a dataset is a feature, not coverage). */
  datasets: [
    "record_explanations",
    "members",
    "relationships",
    "records",
    "measurements",
    "metric_ranges",
    "cycle_preferences",
    "doses",
    "episodes",
    "care_providers",
    "insurance_policies",
    "insurance_claims",
    "medical_expenses",
    "newborn_logs",
    "genetic_variants",
    "treatment_cycles",
    "annotations",
    "assessments",
    "daily_checkins",
    "stand_tests",
    "events",
    "documents",
    "collections",
    "lab_panels",
    "supplements",
    "supplement_intakes",
    "cycle_logs",
    "workouts",
    "workout_routines",
    "workout_plans",
    "sleep_entries",
    "food_entries",
    "nutrition_goals",
    "meal_presets",
    "pregnancies",
    "pregnancy_logs",
    "immunizations",
    "journal_entries",
    "social_histories",
    "intake_submissions",
    "weight_goals",
    "workout_goals",
    "hubs",
  ] as string[],
  /** Dataset key → why this build deliberately does NOT render it. Empty, and meant to stay
   *  that way: every dataset an archive carries has a page. */
  datasets_excluded: {} as Record<string, string>,
  /** Viewer-derived keys (`VIEWER_DATASET_KEYS` — delivered through boot rather than
   *  `data/`, e.g. `measurements_daily`) that a section renders. */
  viewer_data_keys: ["measurements_daily", "hub_data"] as string[],
  /** Named viewer features present in this build — section flags plus the shell's own
   *  capabilities. */
  features: [
    // The shell's own.
    "overview",
    "member_scope",
    "search",
    // The relationships an archive has always carried, drawn for the first time.
    "family_tree",
    // Every section flag, in registry order.
    "assessments",
    "episodes",
    "sleep",
    "journal",
    "nutrition",
    "medications",
    "supplements",
    "exercise",
    "exercise_classes",
    "treatments",
    "cycle",
    "growth",
    "pregnancy",
    "newborn",
    "condition_hubs",
    "documents",
    "labs",
    "immunizations",
    "screening",
    "care_team",
    "insurance",
    "family_history",
    "genetics",
    "reports",
  ] as string[],
  /** Feature name → why it is not applicable/available offline. Mirrors the flagged entries
   *  of `NAV_NA` plus `FEATURES_NA` (the app-only keys that are not nav routes) in
   *  `src/registry.tsx`. Every flag key the app knows is in `features` or here. */
  features_na: {
    assistant: "requires the live AI backend",
    caregiver: "a shared-care view over live accounts, which an archive doesn't carry",
    connections: "links between live accounts",
    year_review: "a generated annual story, assembled live rather than exported",
    data_quality: "server-computed data-quality checks",
    support: "opens tickets with the operator — needs the live service",
    email_in: "forwarding addresses, processor consent and transient mail staging are never exported",
    travel: "catalog-driven; travel vaccines appear under Immunisations",
    intimacy_log: "intimacy days are inside the Cycle section of this archive, which is hidden when Cycle is switched off; adding entries needs the live app",
    voice: "the voice assist is a live AI feature, not a page",
  } as Record<string, string>,
};
