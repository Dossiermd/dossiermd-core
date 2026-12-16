import type { ReportSection } from "./types";

/** The physician-report sections in canonical (display) order, with friendly labels.
 *  One place so the share dialog, the builder, the break-glass picker and the offline viewer
 *  agree on names + ordering. The doctor-v1 twin of `app/schemas/__init__.py`
 *  (`REPORT_SECTIONS`/`REPORT_SECTION_LABELS`) ↔ Android `ui/ReportSections.kt` ↔ iOS
 *  `UI/ReportSections.swift`; pinned by `tests/fixtures/report_sections_doctor_v1.json`. */
export const REPORT_SECTIONS: { key: ReportSection; label: string }[] = [
  { key: "profile", label: "Profile & demographics" },
  { key: "records", label: "Conditions & records" },
  { key: "measurements", label: "Measurements" },
  { key: "labs", label: "Lab / test results" },
  { key: "hereditary", label: "Hereditary risk" },
  { key: "supplements", label: "Supplements" },
  { key: "treatments", label: "Treatment cycles" },
  { key: "lifestyle", label: "Lifestyle / social history" },
  { key: "nutrition", label: "Food diary" },
  { key: "exercise", label: "Exercise" },
  { key: "sleep", label: "Sleep" },
  { key: "assessments", label: "Assessment scores" },
  { key: "documents", label: "Documents" },
  { key: "cycle", label: "Menstrual cycle" },
  { key: "triggers", label: "Trigger patterns" },
];

export const REPORT_SECTION_KEYS: ReportSection[] = REPORT_SECTIONS.map((s) => s.key);

/** What a fresh report holds: no relatives, no sensitive domain (twin of the backend's
 *  `SAFE_REPORT_SECTIONS`). */
export const SAFE_REPORT_SECTIONS: ReportSection[] = [
  "profile",
  "records",
  "measurements",
  "labs",
  "supplements",
  "treatments",
  "lifestyle",
  "exercise",
  "sleep",
  "documents",
];

/** Off until ticked: hereditary describes relatives. */
export const OPTIONAL_REPORT_SECTIONS: ReportSection[] = ["hereditary"];

/** Off until ticked: food diary, every questionnaire (incl. mental-health scores), menstrual
 *  cycle and trigger patterns. */
export const SENSITIVE_REPORT_SECTIONS: ReportSection[] = ["nutrition", "assessments", "cycle", "triggers"];

/** Every section a report must be asked for EXPLICITLY — twin of the backend's
 *  `DEFAULT_OFF_REPORT_SECTIONS`. */
export const DEFAULT_OFF_REPORT_SECTIONS: ReportSection[] = REPORT_SECTION_KEYS.filter(
  (k) => !SAFE_REPORT_SECTIONS.includes(k),
);

/** Each section's availability flag(s); any one on is enough, and a section with none is always
 *  available. Twin of the backend's `REPORT_SECTION_FEATURES` (`app/services/report_sections.py`),
 *  pinned by the shared fixture's "features" — the server 404s an explicit unavailable section. */
export const REPORT_SECTION_FEATURES: Partial<Record<ReportSection, readonly string[]>> = {
  measurements: ["measurements"],
  labs: ["labs"],
  hereditary: ["family_history"],
  supplements: ["supplements", "medications"],
  treatments: ["treatments"],
  nutrition: ["nutrition"],
  exercise: ["exercise"],
  sleep: ["sleep"],
  assessments: ["assessments"],
  documents: ["documents"],
  cycle: ["cycle"],
  triggers: ["trigger_finder"],
};

/** The sections this unit's OPERATOR flags allow, in registry order (a personally hidden page
 *  still prints; the server checks the operator/plan flags only). */
export function availableReportSections(isOn: (flag: string) => boolean): ReportSection[] {
  return REPORT_SECTION_KEYS.filter((k) => {
    const features = REPORT_SECTION_FEATURES[k];
    return !features || features.some(isOn);
  });
}

/** What actually goes on the wire: the ticked sections that are still available, in registry
 *  order. A saved template holding a now-off section shows it unavailable and never sends it. */
export function sendableReportSections(
  selected: Iterable<ReportSection>,
  available: readonly ReportSection[],
): ReportSection[] {
  const ticked = new Set(selected);
  return REPORT_SECTION_KEYS.filter((k) => ticked.has(k) && available.includes(k));
}

/** The status a schedule paused for section review carries (twin of the backend's
 *  `REVIEW_REQUIRED_STATUS`); such a row offers no Resume until the report is reviewed/edited. */
export const REVIEW_REQUIRED_STATUS = "Review this report’s sections before scheduled sending resumes.";

/**
 * The selection a picker opens with, in registry order. No preset → the safe defaults the
 * caller can offer. A preset keeps only its available safe keys: an off-default section it
 * names is shown UNTICKED until the person ticks it, an unknown key is dropped, and an empty
 * preset stays empty (never converted into defaults).
 */
export function initialReportSections(
  available: readonly ReportSection[],
  preset?: readonly string[] | null,
): ReportSection[] {
  const allowed = (k: ReportSection) => available.includes(k) && SAFE_REPORT_SECTIONS.includes(k);
  if (preset == null) return REPORT_SECTION_KEYS.filter(allowed);
  return REPORT_SECTION_KEYS.filter((k) => preset.includes(k) && allowed(k));
}

/** The relatives acknowledgment is asked only when the report really carries relatives' rows. */
export function reportNeedsHereditaryAcknowledgment(report: { hereditary?: readonly unknown[] | null }): boolean {
  return (report.hereditary ?? []).length > 0;
}

/**
 * Staged renderer boundary: true only when `ReportView` visibly renders everything the
 * report carries. `ReportView` has no documents block yet, so ANY nonempty `documents` array is
 * an incomplete preview — whatever sections were ticked. A selected-but-empty documents section
 * is complete. Shared by the web review and the offline viewer's Print hold; row 3 changes it
 * only together with a documents renderer and its tests.
 */
export function reportRendererComplete(report: { documents?: readonly unknown[] | null }): boolean {
  return (report.documents ?? []).length === 0;
}

/** True when the assembled report carries nothing in any section (review copy "No data in these
 *  sections"). Field names follow `ReportOut`. */
export function reportIsEmpty(report: object): boolean {
  const r = report as Record<string, unknown>;
  const lists = [
    "records", "measurements", "measurement_summaries", "labs", "immunizations", "hereditary",
    "supplements", "treatments", "nutrition", "exercise", "assessments", "documents", "triggers",
  ];
  if (lists.some((k) => Array.isArray(r[k]) && (r[k] as unknown[]).length > 0)) return false;
  return ["profile", "lifestyle", "sleep", "cycle", "hub"].every((k) => r[k] == null);
}

const LABELS: Record<ReportSection, string> = Object.fromEntries(
  REPORT_SECTIONS.map((s) => [s.key, s.label]),
) as Record<ReportSection, string>;

export function reportSectionLabel(key: ReportSection): string {
  return LABELS[key] ?? key;
}

/** A record, as far as clinical grouping is concerned — the two fields that decide the pile
 *  it lands in. Satisfied by both `ReportRecord` and the API's `Record`. */
export interface GroupableRecord {
  record_type: string;
  ended_on?: string | null;
}

/**
 * Split records into the piles a visit summary reads in — allergies, current vs resolved
 * conditions, immunisations, medications, everything else.
 *
 * One definition, because more than one surface renders a person's record list this way
 * (`ReportView`, and the offline archive viewer's person page) and two copies of "which types
 * count as an allergy" is exactly how the two drift apart.
 */
export function groupClinicalRecords<T extends GroupableRecord>(
  records: T[],
): {
  allergies: T[];
  activeConditions: T[];
  pastConditions: T[];
  immunisations: T[];
  medications: T[];
  other: T[];
} {
  const isAllergyType = (t: string) => t === "allergy" || t === "intolerance";
  const conditions = records.filter((x) => x.record_type === "condition");
  return {
    allergies: records.filter((x) => isAllergyType(x.record_type)),
    activeConditions: conditions.filter((x) => !x.ended_on),
    pastConditions: conditions.filter((x) => x.ended_on),
    immunisations: records.filter((x) => x.record_type === "immunization"),
    medications: records.filter((x) => x.record_type === "medication"),
    other: records.filter(
      (x) =>
        !isAllergyType(x.record_type) &&
        !["condition", "immunization", "medication"].includes(x.record_type),
    ),
  };
}
