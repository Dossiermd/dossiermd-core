// The set of optional, flag-gated features a user may hide from their OWN navigation
// (Settings → Menu features). This is a personal declutter preference — e.g. hiding the
// "Menstrual cycle" page when it doesn't apply — not an operator gate: hiding removes the
// nav item and makes its route render a "you hid this, show it again?" panel
// (`FeatureOffPage`); the backend data/endpoints stay reachable.
//
// The keys must match the nav `flag` keys in AppShell.tsx (a feature with no flag — Me,
// People, Measurements, Calendar, Settings, … — is core and always shown, so it's absent
// here). Twin: Android `HIDEABLE_FEATURES` in ui/AppRoot.kt — keep keys + grouping in sync.
// The `group` field is used by both clients for display; on web the Settings → Menu features
// card also groups toggles under these labels for scannability (unknown groups fall through
// to a trailing "Other" bucket on web — presentation only, no schema change).

export interface HideableFeature {
  key: string;
  label: string;
  group: string;
}

// Grouped in nav order so the toggle list mirrors the sidebar the user is decluttering.
export const HIDEABLE_FEATURES: HideableFeature[] = [
  { key: "assistant", label: "Assistant", group: "General" },
  { key: "caregiver", label: "Caregiver overview", group: "General" },
  { key: "assessments", label: "Assessments & surveys", group: "Track" },
  { key: "episodes", label: "Episodes", group: "Track" },
  { key: "sleep", label: "Sleep", group: "Track" },
  { key: "journal", label: "Journal", group: "Track" },
  { key: "nutrition", label: "Nutrition", group: "Track" },
  { key: "medications", label: "Medications", group: "Track" },
  { key: "supplements", label: "Supplements", group: "Track" },
  { key: "exercise", label: "Exercise", group: "Track" },
  { key: "exercise_classes", label: "Exercise — classes", group: "Track" },
  { key: "treatments", label: "Treatment cycles", group: "Track" },
  { key: "cycle", label: "Menstrual cycle", group: "Track" },
  { key: "intimacy_log", label: "Intimacy quick-log", group: "Track" },
  { key: "pregnancy", label: "Pregnancy", group: "Track" },
  { key: "newborn", label: "Newborn", group: "Track" },
  { key: "growth", label: "Growth", group: "Track" },
  { key: "condition_hubs", label: "Condition hubs", group: "Records" },
  { key: "documents", label: "Documents", group: "Records" },
  { key: "email_in", label: "Inbox", group: "Records" },
  { key: "labs", label: "Lab results", group: "Records" },
  { key: "immunizations", label: "Immunisations", group: "Records" },
  { key: "travel", label: "Travel health", group: "Records" },
  { key: "screening", label: "Screening", group: "Records" },
  { key: "care_team", label: "Care team", group: "Records" },
  { key: "insurance", label: "Insurance", group: "Records" },
  { key: "family_history", label: "Family history", group: "Records" },
  { key: "genetics", label: "Genetics", group: "Records" },
  { key: "connections", label: "Connections", group: "Sharing" },
  { key: "reports", label: "Reports", group: "Data" },
  { key: "year_review", label: "Year in review", group: "Data" },
  { key: "data_quality", label: "Data quality", group: "Data" },
  // NOTE: "support" is deliberately NOT hideable (operator flag gating only) — hiding it
  // would dead-end the operator-reply bell deep-link while notifications keep arriving.
  // It's a system surface like Settings/Activity log. Twin: ui/AppRoot.kt.
  // NOTE: "voice" is deliberately NOT hideable either — it's a global HEADER ASSIST action
  // (the mic button, like Search), not a nav page, so there's nothing in the menu to declutter.
  // It stays operator-flag-gated only. Twin: ui/AppRoot.kt.
];

// Distinct group headings in first-appearance (nav) order, for the settings UI.
export const HIDEABLE_FEATURE_GROUPS: string[] = HIDEABLE_FEATURES.reduce<string[]>((acc, f) => {
  if (!acc.includes(f.group)) acc.push(f.group);
  return acc;
}, []);
