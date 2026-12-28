import type { HubShare } from "@/lib/hubTypes";
// Mirrors the API's response shapes (app/schemas). Enum unions and pure read-DTOs are
// ALIASED to the generated OpenAPI types (Schemas[...] from api.gen.ts) so they can't drift
// from the backend — see CLAUDE.md "Cross-platform contract". Regenerate after backend
// changes with `npm run gen:api`. Types that deliberately narrow a backend plain-`str` field
// to a literal union (the workout/exercise/supplement family) or add editor-only optional ids
// stay hand-written and are reconciled by diff.

import type { Schemas } from "@/lib/schema";
// Defined in the journal twin module (mirrored in Kotlin/Swift), not re-declared here.
import type { JournalVisibility } from "@/lib/journal";
// Defined in the dose-schedule twin module (mirrored in Python/Kotlin/Swift); re-exported.
import type { DoseSchedule } from "@/lib/doseSchedule";
import type { RefSource } from "@/lib/labs";
export type { DosePattern, DoseSchedule, DoseSlot, SlotLabel } from "@/lib/doseSchedule";

// Enum unions — generated from the backend's enums (identical members).
export type Role = Schemas["Role"];
export type CaregiverOverview = Schemas["CaregiverOverviewOut"];
export type CaregiverMemberRow = Schemas["CaregiverMemberRow"];
export type BiologicalSex = Schemas["BiologicalSex"];
export type RelationType = Schemas["RelationType"];
export type RecordType = Schemas["RecordType"];
export type InheritancePattern = Schemas["InheritancePattern"];

export type TokenPair = Schemas["BrowserSessionOut"];

export interface Unit {
  id: string;
  name: string;
  is_personal: boolean;
  role: Role;
  pending_role?: Role | null;
}

export interface UnitCreated extends Unit {
  recovery_code: string;
  recovery_message: string;
}

export interface Me {
  id: string;
  email: string;
  email_status: Schemas["MeResponse"]["email_status"];
  pending_email?: Schemas["MeResponse"]["pending_email"];
  // Whether this instance really sends email; absent on an older server, read as true.
  email_configured?: boolean;
  display_name: string;
  is_superuser: boolean;
  // Shared read-only demo session — drives the demo banner + disabled-visible write gating.
  is_demo: boolean;
  country: string | null; // self-declared ISO-3166 alpha-2 (geo flag targeting)
  timezone: string | null; // preferred IANA timezone (account default for date display)
  date_style?: Schemas["MeResponse"]["date_style"];
  time_style?: Schemas["MeResponse"]["time_style"];
  temperature_unit: "c" | "f" | null; // preferred temperature unit (null = default °C)
  unit_system: "metric" | "imperial" | null; // measurement unit default (null = metric); synced
  // Feature keys the user hid from their own nav (personal preference, synced). A feature shows
  // iff its operator flag is on AND its key is not here; hiding never gates the backend.
  hidden_features: string[];
  // Starred condition hubs (record ids) — the nav's per-user quick-access list, synced
  // across devices like hidden_features. Stale ids are dropped client-side.
  favorite_hubs: string[];
  // When the user accepted the one-time "informational only, not medical advice" notice;
  // null = not yet → a blocking notice is shown.
  disclaimer_acknowledged_at: string | null;
  // First-run onboarding progress, keyed by onboarding key → "done" | "skipped" (absent =
  // not started). Merged (never replaced) via PATCH /me; synced across devices.
  onboarding: Record<string, string>;
  // What the user said they want from the app (welcome-wizard goal gate): a subset of
  // condition / family / documents / everyday, in that fixed order. Replaced whole via PATCH /me.
  // Absent from an older server: read it as [].
  goals?: string[];
  units: Unit[];
  // TOTP on or any passkey held; absent on an older server, where the prompt stays hidden.
  mfa_enrolled?: Schemas["MeResponse"]["mfa_enrolled"];
  // Families this person owns whose recovery phrase nobody holds.
  recovery_phrase_needed?: Schemas["MeResponse"]["recovery_phrase_needed"];
  // When a held password reset takes effect; null or absent when none waits.
  reset_hold_release_at?: Schemas["MeResponse"]["reset_hold_release_at"];
  reset_hold_kind?: Schemas["MeResponse"]["reset_hold_kind"];
}

// Global search — derived from the generated contract.
export type SearchHit = Schemas["SearchHit"];
export type SearchResults = Schemas["SearchResults"];

export type AdminStats = Schemas["AdminStats"];

export type AdminUser = Schemas["AdminUserOut"];

// Central "Sharing & access" dashboard item — derived from the generated contract.
export type ShareOverviewItem = Schemas["ShareOverviewItem"];

export type ScanStatus = Schemas["ScanStatus"];

export interface Member {
  id: string;
  display_name: string;
  relationship_label: string | null;
  sex: BiologicalSex | null;
  birth_year: number | null;
  birth_date: string | null;
  is_deceased: boolean;
  deceased_on: string | null;
  deceased_on_approximate: boolean;
  blood_type: string | null;
  // Preferred nightly sleep in minutes (240-840); null = the 8-hour default.
  sleep_target_min?: number | null;
  is_self: boolean;
  // Set when this person has their own login (claimed). Null = managed person.
  user_id: string | null;
  has_photo: boolean;
  // Malware-scan state of the profile photo (null/absent = servable: an older server).
  photo_scan_status?: ScanStatus | null;
  // Connected unit this person is identity-linked to (confirmed MemberLink), if any.
  linked_unit_name: string | null;
  // Who may READ this person's journal — "private" (default) or "family". Only the author
  // may change it. Optional so an older cached member
  // payload still type-checks; readers treat a missing value as "private".
  journal_visibility?: JournalVisibility;
  // True when this person's journal was written under a login that is no longer linked to
  // them — nobody may open it (server-derived). Optional so an
  // older cached payload still type-checks; readers treat a missing value as false.
  journal_sealed?: boolean;
}

// Which offer an invitation carries — "join this family with a login" vs "set up your
// OWN account and take your record with you". Narrows the backend's plain `str`.
export type InvitationKind = "join" | "graduation";

// What happened to an invite email in THIS response (create / graduation-invite / resend).
// Never proof of delivery — render it only through lib/invites.ts inviteDeliveryMessage.
export type EmailDelivery = "sent" | "not_configured" | "failed";

export interface Invitation {
  id: string;
  family_id: string;
  email: string;
  role: Role;
  status: "pending" | "accepted" | "revoked";
  member_id: string | null;
  kind: InvitationKind;
  created_at: string;
  expires_at: string;
  token: string | null;
  // Set only on create / graduation-invite / resend responses; null/absent on lists.
  email_delivery?: EmailDelivery | null;
}

export interface InvitationLookup {
  valid: boolean;
  role?: Role | null;
  email: string | null;
  family_id?: string | null;
  family_name: string | null;
  // Name the invitee will be given (from the person the invite claims); when set,
  // the accept page hides the name field.
  invited_name: string | null;
  kind: InvitationKind;
  // Graduation invites only: accepting will ALSO link the new family with this one (the
  // inviter chose "keep the families connected") — the accept page must disclose it.
  keep_connected?: boolean;
}

export type Membership = Schemas["MembershipOut"];

export interface ExtractedMeasurement {
  metric_type: MetricType;
  value: number;
  value2: number | null;
  unit: string | null;
  label: string;
  // The surrounding line the value was read from — shown so the reviewer sees the context.
  context: string;
  // ISO datetime detected on the reading's line, if any (a doc can hold many at once).
  measured_at: string | null;
  // Aggregate qualifier ("mean"/"min"/"max"/…) when the line is a summary statistic,
  // not a point-in-time reading — badge it and default the row to excluded.
  qualifier: string | null;
  // Which reader produced this candidate (backend app/services/extract_llm.py): "regex" is
  // the deterministic parser, "llm" the optional AI second reader, "both" when they agreed.
  // Widened to string on the wire; kept as a union here so the UI switch is exhaustive.
  source: "regex" | "llm" | "both";
  // Set when the two readers disagreed about this reading — human-readable, names the other
  // value. The review UI sorts these first.
  conflict: string | null;
}

export interface DocumentExtract {
  member_id: string;
  text_preview: string;
  candidates: ExtractedMeasurement[];
  extraction_review_version?: Schemas["DocumentExtractOut"]["extraction_review_version"];
}

export type LabExtract = Schemas["DocumentLabExtractOut"];
export type ExtractedLabResult = Schemas["ExtractedLabResult"];

export type Integration = Schemas["IntegrationOut"];

export type SleepEntry = Schemas["SleepEntryOut"];
export type CycleLog = Schemas["CycleLogOut"];
export type CyclePreference = Schemas["CyclePreferenceOut"];
export type Pregnancy = Schemas["PregnancyOut"];
export type PregnancyLog = Schemas["PregnancyLogOut"];
export type PregnancyLogKind = "kick_session" | "contraction";
export type Immunization = Schemas["ImmunizationOut"];

// A meal slot name. The four defaults below are the common ones, but a person can customise
// their meal structure (NutritionGoal.meals), so any string is valid.
export type Meal = string;

export type Nutrients = Schemas["Nutrients"];

export interface FoodCatalogItem extends Nutrients {
  id: string;
  name: string;
  brand: string | null;
  serving_qty: number;
  serving_unit: string;
  verified: boolean;
  is_custom: boolean;
  // custom | seed | off | usda — absent from servers older than the attribution.
  source?: string;
}

// Ingestion status of a bulk food database (Open Food Facts / USDA), for the
// site-admin "Food databases" panel. Mirrors FoodSourceStatusOut.
export interface FoodSourceStatus {
  source: "off" | "usda";
  status: "idle" | "running" | "ok" | "error";
  schedule: string | null;
  running_progress: number;
  total_items: number;
  last_import_at: string | null;
  last_import_seen: number;
  last_import_imported: number;
  last_import_skipped: number;
  last_delta_at: string | null;
  last_delta_imported: number;
  last_error: string | null;
}

// Ingestion status of a bulk medical-code set (ICD-10-CM / SNOMED CT), for the
// site-admin "Medical codes" panel. Mirrors CodeSourceStatusOut.
export interface CodeSourceStatus {
  source: "icd10" | "snomed";
  status: string;
  schedule: string | null;
  running_progress: number;
  total_items: number;
  last_import_at: string | null;
  last_import_seen: number;
  last_import_imported: number;
  last_import_skipped: number;
  last_error: string | null;
}

export interface FoodEntry {
  id: string;
  member_id: string;
  logged_on: string; // YYYY-MM-DD
  meal: Meal;
  name: string;
  brand: string | null;
  quantity: number;
  serving_unit: string;
  nutrients: Nutrients;
  // How the numbers were arrived at (Tier-0 provenance). Optional here so existing fixtures
  // and older cached rows stay valid; absent reads as "manual" via `foodSourceLabel`.
  source?: FoodSource;
  confidence?: number | null;
  meal_photo_id?: string | null;
}

export type NutritionGoal = Schemas["NutritionGoalOut"];

// --- estimating a meal from a photo or a description ---
// Provenance for a logged row. Generated, so the union can't drift from FoodEntrySource.
export type FoodSource = Schemas["FoodEntrySource"];
export type MealPhoto = Schemas["MealPhotoOut"];
export type EstimatedItem = Schemas["EstimatedItemOut"];
export type FoodEstimate = Schemas["FoodEstimateOut"];
export type FoodEstimateStatus = Schemas["FoodEstimateStatusOut"];

// A reusable saved meal: a name + defined macros that can be re-logged to the diary in
// one tap. `member_id` null = shared across the family. The default `meal` is applied
// when logging unless overridden.
export interface MealPreset {
  id: string;
  name: string;
  meal: Meal;
  items: string | null;
  member_id: string | null;
  nutrients: Nutrients;
}

// --- exercise / workouts ---

export type MeasurementType =
  | "weight_reps"
  | "bodyweight_reps"
  | "weighted_bodyweight"
  | "assisted_bodyweight"
  | "duration"
  | "distance_duration"
  | "reps_only";

export type SetType = "warmup" | "working" | "drop" | "failure" | "amrap";

export interface ExerciseCatalogItem {
  id: string;
  name: string;
  measurement_type: MeasurementType;
  category: string;
  primary_muscles: string[];
  secondary_muscles: string[];
  equipment: string | null;
  mechanic: string | null;
  force: string | null;
  met: number;
  default_unit: string | null;
  is_distance_based: boolean;
  verified: boolean;
  is_custom: boolean;
}

export interface WorkoutSet {
  id?: string;
  set_type: SetType;
  completed: boolean;
  weight: number | null;
  reps: number | null;
  distance_m: number | null;
  duration_seconds: number | null;
  rpe: number | null;
  rir: number | null;
  note: string | null;
}

export interface WorkoutExercise {
  id?: string;
  catalog_item_id: string | null;
  name: string;
  measurement_type: MeasurementType;
  superset_group: number | null;
  rest_seconds: number | null;
  note: string | null;
  sets: WorkoutSet[];
}

// One GPS fix on a cardio route (Tier-1, lazy-loaded via getWorkoutRoute). t = epoch seconds.
export interface RoutePoint {
  lat: number;
  lng: number;
  ele?: number | null;
  t?: number | null;
  hr?: number | null;
  cad?: number | null;
}

export interface WorkoutSession {
  id: string;
  member_id: string;
  performed_on: string; // YYYY-MM-DD
  activity_type: string;
  status: string;
  started_at: string | null;
  ended_at: string | null;
  source: string;
  position: number;
  title: string | null;
  notes: string | null;
  // Attended-class metadata (classes-family sessions).
  class_name?: string | null;
  studio?: string | null;
  instructor?: string | null;
  exercises: WorkoutExercise[];
  // Tier-0 GPS route summary (the full track is fetched lazily).
  has_route?: boolean;
  total_distance_m?: number | null;
  elevation_gain_m?: number | null;
  elevation_loss_m?: number | null;
  moving_seconds?: number | null;
  break_count?: number | null;
  // When building a session with a recorded/imported track, send the points here.
  route?: RoutePoint[] | null;
  source_app?: string | null;
  external_id?: string | null;
  duration_min?: number | null;
  elapsed_seconds?: number | null;
  avg_hr?: number | null;
  max_hr?: number | null;
  calories?: number | null;
  tz_offset_min?: number | null;
}

export interface RoutineSet {
  set_type: SetType;
  weight: number | null;
  reps: number | null;
  distance_m: number | null;
  duration_seconds: number | null;
}

export interface RoutineExercise {
  catalog_item_id: string | null;
  name: string;
  measurement_type: MeasurementType;
  superset_group: number | null;
  rest_seconds: number | null;
  sets: RoutineSet[];
}

export interface WorkoutRoutine {
  id: string;
  name: string;
  activity_type: string;
  member_id: string | null;
  notes: string | null;
  exercises: RoutineExercise[];
  shared: boolean;
}

export type WorkoutPlan = Schemas["WorkoutPlanOut"];
export type WorkoutPlanDay = Schemas["WorkoutPlanDay"];
export type WorkoutPlanCreate = Schemas["WorkoutPlanCreate"];

export interface WorkoutGoal {
  member_id: string;
  weekly_sessions_target: number;
  weekly_active_minutes_target: number;
  weekly_sets_target: number | null;
  weekly_distance_m_target: number | null;
  max_hr_override: number | null;
  resting_hr: number | null;
}

// Derived from `schedule` since the dose-schedule change: "custom" = anything richer than the
// five legacy values. Kept as a coarse summary for old clients and the public API.
export type SupplementFrequency =
  | "daily"
  | "twice_daily"
  | "thrice_daily"
  | "weekly"
  | "as_needed"
  | "custom";

export interface Supplement {
  id: string;
  member_id: string;
  active: boolean;
  frequency: SupplementFrequency;
  // When it is taken (Tier-0) — the source of truth. Optional because archives and cached
  // snapshots predate it: always read through `scheduleOf` / `isDueToday` (lib/doseSchedule).
  schedule?: DoseSchedule;
  // Server-derived: today is a dose day for `schedule`.
  due_today?: boolean;
  // A finite course (e.g. antibiotics) vs an ongoing regimen (e.g. blood pressure).
  is_course: boolean;
  // Derived: a course past its planned end; days left in an active course (0 = today).
  course_complete: boolean;
  days_remaining: number | null;
  started_on: string | null;
  ended_on: string | null;
  // Every recorded period, oldest first. `started_on`/`ended_on` above are only the CURRENT
  // period — reactivation clears the end date — so this is the history the regimen overlay
  // draws. Optional because an archive exported before an earlier migration has no spans.
  spans?: { started_on: string; ended_on: string | null }[];
  // The first day the current schedule set the doses; null = since the start. Adherence leaves
  // earlier days out. Optional because older archives and cached snapshots predate it.
  schedule_from?: string | null;
  name: string;
  brand: string | null;
  dose: number | null;
  dose_unit: string | null;
  form: string | null;
  // A time-of-day label (morning/noon/…/bedtime), or null when unset.
  timing: string | null;
  // Food-relationship label ("with_food", "empty_stomach", …) — distinct from `timing`
  // (time of day). Null = no preference.
  intake_timing: string | null;
  // "supplement" | "medication" — same machinery, two pages.
  kind: string;
  // Medication-specific (decrypted): how it's taken + who prescribed it.
  route: string | null;
  prescriber: string | null;
  // Optional product / source URL for this supplement.
  source_url: string | null;
  notes: string | null;
  // Optional storage instructions ("Keep refrigerated", …).
  storage: string | null;
  // Optional nutrient contributions per dose-day (nutrient key -> amount).
  nutrients: Record<string, number>;
  // Structured identity. supplement_class is always populated (stored override or derived
  // from the name server-side). code_system = "unii" when a UNII is set; unii_code/_display
  // are the coded substance (decrypted).
  supplement_class: string | null;
  code_system: string | null;
  unii_code: string | null;
  unii_display: string | null;
  // "Keep private": excluded from reports, the caregiver digest, and the assistant.
  exclude_from_processing: boolean;
  // taken_today = today's target met; doses_today = #logged today; target_per_day =
  // doses per dose day (the schedule's slot count — weekly is 1); null only for as_needed.
  taken_today: boolean;
  doses_today: number;
  target_per_day: number | null;
  // Fraction 0..1: doses taken / doses expected over the active days in the last 30
  // (schedule-aware — non-dose days expect nothing); null for as_needed (no schedule to compare).
  adherence_30d: number | null;
  // Why there is no figure yet, and when there will be; null for as_needed.
  // Optional: responses cached before the field existed omit it (regimenHistoryMessage then
  // works it out locally).
  adherence_availability?: Schemas["AdherenceAvailabilityOut"] | null;
  reminder_event_id: string | null;
  // "HH:MM" clock-times of this supplement's current reminders (for edit prefill).
  reminder_times: string[];
  // Supply tracking: null/absent = tracking off. The server computes
  // every quantity, status and date; clients only format (lib/supply.ts). Optional because
  // archives and cached snapshots predate it.
  supply?: Schemas["SupplyOut"] | null;
}

export interface SupplementIntake {
  id: string;
  supplement_id: string;
  member_id: string;
  taken_on: string; // YYYY-MM-DD
  taken_at: string | null;
  source: string;
  // A different dose taken for this occurrence (when "taken — adjusted"); null = the
  // regimen's standard dose.
  dose: string | null;
  // Not on the wire yet (a later status change): missing = taken. Kept optional so a
  // future "skipped" or unknown status reaches the nutrient evidence instead of being cast away.
  status?: string | null;
}

export interface SupplementCatalogItem {
  id: string;
  name: string;
  default_dose: number | null;
  default_unit: string | null;
  form: string | null;
  category: string | null; // ingredient class — same vocabulary as SUPPLEMENT_CLASSES
  unii: string | null; // FDA UNII substance code (seeded / DSLD-imported), if known
  source: string; // seed | custom | dsld
  is_custom: boolean;
}

export type TaxonomySystem = Schemas["TaxonomySystem"];

export type NutritionUnits = Schemas["NutritionUnits"];

// app/schemas RecordOut ↔ Android RecordOut ↔ iOS RecordOut. `date_precision` is day/year/unknown;
// a year record carries `occurred_year` and no `occurred_on` (render with lib/records helpers).
// `onset_age_precision` is absent on old payloads (offline vault, archives) and reads as
// unknown, so it is optional here although the server always sends it.
export type MedicalRecord = Omit<Schemas["RecordOut"], "onset_age_precision"> & {
  onset_age_precision?: Schemas["RecordOut"]["onset_age_precision"];
};

// app/schemas ↔ Android data/ApiModels.kt ↔ iOS Data/ApiModelsClinical.swift.
export type ConditionConcept = Schemas["ConditionConceptOut"];
export type ConditionCatalogOut = Schemas["ConditionCatalogOut"];

export type AuditEntry = Schemas["AuditEntryOut"];

export type UnitUsage = Schemas["UsageOut"];

export type Relationship = Schemas["RelationshipOut"];

export interface TreeNode extends Member {
  degree: number | null;
  // Generation relative to the root: 0 = same level (partners/siblings),
  // -1 = parents, -2 = grandparents, +1 = children. null = not connected.
  generation: number | null;
  // Kinship label relative to the root, derived from the edges + sex (e.g.
  // "Father", "Daughter", "Father-in-law"). null = no relation derivable.
  relation: string | null;
}
export interface TreeEdge {
  from_member_id: string;
  to_member_id: string;
  relation_type: RelationType;
}
export interface TreeResponse {
  root_member_id: string;
  nodes: TreeNode[];
  edges: TreeEdge[];
}

export interface FamilyHistoryEntry {
  shared_id: string;
  owner_family_id: string;
  owner_family_name: string | null;
  source_member_id: string;
  source_member_name: string | null;
  linked_member_id: string | null;
  degree: number | null;
  // True when the subject's relatedness to the source person is known, so a null degree means
  // "not a close blood relative"; false/absent = relatedness unknown (never "unrelated").
  relatedness_known?: boolean;
  record_type: RecordType;
  title: string;
  body: string | null;
  occurred_on: string | null;
  // The onset date is a best guess (render with the app's "~" prefix). Absent on old shares.
  occurred_on_approximate?: boolean;
  // Null/absent on old payloads → day when occurred_on is set, else unknown.
  date_precision?: Schemas["FamilyHistoryEntry"]["date_precision"];
  occurred_year?: number | null;
  // Typed age at onset; absent on old payloads → unknown (lib/recordOnset.ts).
  onset_age_years?: number | null;
  onset_age_precision?: Schemas["FamilyHistoryEntry"]["onset_age_precision"];
  inheritance_pattern: InheritancePattern | null;
  shared_at: string;
}

// One hereditary condition recorded for a *blood relative* of a person — surfaced on
// that person's profile so they see their inherited risk in one place. Tier-0-safe;
// `relation`/`degree` are derived relative to the person whose risk this is.
export interface HereditaryRiskItem {
  title: string;
  // The relative's own condition code, to group records of one condition; null on the report.
  code_system?: string | null;
  code?: string | null;
  relative_id: string;
  relative_name: string | null; // null on the shared physician report (third-party privacy)
  relation: string | null;
  degree: number | null;
  inheritance_pattern: string | null;
  occurred_on: string | null;
  occurred_on_approximate?: boolean;
  date_precision?: Schemas["HereditaryRiskItem"]["date_precision"];
  occurred_year?: number | null;
  // Typed age at onset; absent on old payloads → unknown (lib/recordOnset.ts).
  onset_age_years?: number | null;
  onset_age_precision?: Schemas["HereditaryRiskItem"]["onset_age_precision"];
}

export type SharingPolicy = Schemas["SharingPolicyOut"];

export interface ShareLink {
  id: string;
  // Token + url are returned ONLY in the create response; for security the token is
  // hashed at rest, so list endpoints return null (an existing link can't be re-copied).
  token: string | null;
  url: string | null;
  // The generated password, returned ONCE at creation (only its hash is stored).
  password?: string | null;
  // Whether the link requires a password at the viewer.
  password_protected?: boolean;
  // Whether the link was emailed to a recipient on creation.
  emailed?: boolean;
  expires_at: string;
  created_at: string;
  last_accessed_at: string | null;
  access_count: number;
  // Whether THIS caller may revoke it: its creator, or an owner/admin. Absent from
  // an older server, which let any member revoke — read absent as true.
  can_revoke?: boolean;
}

// Public, no-PHI metadata for a document/collection share link (drives the viewer gate).
export interface ShareLinkMeta {
  kind: "document" | "collection";
  filename: string | null;
  display_name?: Schemas["ShareLinkMeta"]["display_name"];
  content_type: string | null;
  requires_password: boolean;
  expires_at: string;
  // Device-sealed copies (ADR-0061): absent from older servers.
  sealed?: boolean;
  as_of?: string | null;
  kdf?: Schemas["OutwardKdfOut"] | null;
  needs_link_key?: boolean;
  files?: number | null;
}

// Public, no-PHI metadata for a report share link.
export interface ReportShareMeta {
  requires_password: boolean;
  expires_at: string;
  // Device-sealed copies (ADR-0061): absent from older servers.
  sealed?: boolean;
  as_of?: string | null;
  kdf?: Schemas["OutwardKdfOut"] | null;
  needs_link_key?: boolean;
}

// The canonical section keys for a physician report, in display order. Omitted on create =
// the safe defaults; an empty selection is refused.
export type ReportSection =
  | "profile"
  | "records"
  | "measurements"
  | "labs"
  | "hereditary"
  | "supplements"
  | "treatments"
  | "lifestyle"
  | "nutrition"
  | "exercise"
  | "sleep"
  | "assessments"
  | "documents"
  | "cycle"
  | "triggers";

// A time-boxed public link to a read-only physician report for one person, scoped to a
// chosen set of sections. Mirrors ShareLink but adds the section scope + member.
export interface ReportShareLink {
  id: string;
  // Token + url are returned ONLY in the create response; for security the token is
  // hashed at rest, so list endpoints return null (an existing link can't be re-copied).
  token: string | null;
  url: string | null;
  password?: string | null;
  password_protected?: boolean;
  emailed?: boolean;
  sections: ReportSection[];
  // Set when the link shares a hub — a hub id, never a condition name.
  hub_ref?: string | null;

  member_id: string;
  expires_at: string;
  created_at: string;
  revoked_at: string | null;
  last_accessed_at: string | null;
  access_count: number;
  // Server-owned provenance (absent from older servers): "doctor-v1" only after a
  // review; review_required flags a legacy link whose sections go beyond the safe defaults.
  selection_policy_version?: string | null;
  label?: string | null;
  review_required?: boolean;
  // Whether THIS caller may revoke it: its creator, or an owner/admin. Absent = true.
  can_revoke?: boolean;
}

// The public report payload served at POST /capabilities/report/content (no auth). Sections not
// included are empty arrays / null.
export interface ReportProfile {
  name: string;
  sex: BiologicalSex | null;
  birth_year: number | null;
  is_deceased: boolean;
  deceased_on: string | null;
  deceased_on_approximate: boolean;
  blood_type: string | null;
  /** The age from the full birth date, which only the offline report holds; a server report leaves
   *  it out and the age is estimated from the birth year. */
  age_years?: number | null;
}
export interface ReportRecord {
  record_type: RecordType;
  title: string;
  body: string | null;
  occurred_on: string | null;
  ended_on: string | null;
  occurred_on_approximate: boolean;
  date_precision?: Schemas["ReportRecordItem"]["date_precision"];
  occurred_year?: number | null;
  is_hereditary: boolean;
  // Decrypted type-specific detail: allergy {reaction, severity}, medication {dose, route, …}.
  details: Record<string, unknown> | null;
}
export interface ReportMeasurement extends Pick<Measurement, "canonical_value" | "canonical_value2" | "canonical_unit" | "canonical_status" | "canonical_version"> {
  metric_type: MetricType;
  custom_metric: string | null;
  unit: string | null;
  measured_at: string;
  value: number | null;
  value2: number | null;
  /** False: another source supplies that day's total (ADR-0076), so the chart leaves this
   *  reading out of it. Absent on an older payload. */
  counted_in_day_total?: boolean;
}
export interface ReportLabResult {
  analyte: string;
  value: number | null;
  value_text: string | null;
  unit: string | null;
  ref_low: number | null;
  ref_high: number | null;
  /** Where the range came from. Optional: the viewer's report renders
   *  archives written before the field existed. */
  ref_source?: RefSource | null;
  flag: ResultFlag;
}
export interface ReportLabPanel {
  panel_type: string;
  panel_name: string;
  collected_on: string;
  fasting: boolean;
  results: ReportLabResult[];
}
export interface ReportSupplement {
  name: string;
  brand: string | null;
  dose: string | null; // serialised as text in the report (coerced from the numeric dose)
  dose_unit: string | null;
  form: string | null;
  frequency: string | null;
  intake_timing: string | null;
  kind: string; // "supplement" | "medication" — medications render in their own section
  route: string | null;
  prescriber: string | null;
}
export interface ReportDocument {
  filename: string;
  display_name?: Schemas["ReportDocumentItem"]["display_name"];
  document_type: DocumentType;
  document_date: string | null;
  size_bytes: number;
}
export interface ReportCycleSummary {
  logged_days: number;
  last_period_start: string | null;
  avg_cycle_length: number | null;
  avg_period_length: number | null;
  regularity: string | null;
  recent_period_starts: string[];
  recent_symptoms: string[];
}
// A trigger/pattern-finder association in the report (presentation subset of the engine's
// finding — the clinician sees the effect size + tier, not the raw p-value).
export interface ReportTriggerFinding {
  feature: string;
  label: string;
  tier: string; // strong | possible | none | insufficient
  odds_ratio: number | null;
  ci_low: number | null;
  ci_high: number | null;
  direction: string;
  before: number | null;
  after: number | null;
  delta: number | null;
}
export interface ReportTriggerPack {
  pack: string;
  label: string;
  status: string; // locked | ready
  mode: string; // case_crossover | interrupted_time_series
  attacks_logged: number;
  attacks_needed: number;
  window_days: number;
  disclaimer: string;
  findings: ReportTriggerFinding[];
  change_label: string | null;
}

// Diary-style report sections (bounded by the report's window_days).
export interface ReportFoodItem {
  meal: string;
  name: string;
  calories: number | null;
  protein_g: number | null;
  carbs_g: number | null;
  fat_g: number | null;
  // Provenance travels with the row: this report is read by someone other than the patient,
  // and the "Approx" chip only exists on the patient's own screens.
  source: FoodSource;
  estimated: boolean;
}
export interface ReportNutritionDay {
  day: string;
  entries: ReportFoodItem[];
  total_calories: number | null;
  total_protein_g: number | null;
  total_carbs_g: number | null;
  total_fat_g: number | null;
  // Share of this day's calories that came from an estimate (0-1), calorie-weighted.
  estimated_share: number;
  // This day's FOOD-only nutrient totals + reference metadata; absent on old reports.
  nutrient_interpretation?: Schemas["FoodNutrientInterpretationOut"] | null;
}
export interface ReportWorkoutExercise {
  name: string;
  sets: string[]; // display-ready per-set lines ("60 × 8", "5.20 km · 28:30")
}
export interface ReportWorkout {
  performed_on: string;
  activity_type: string;
  title: string | null;
  duration_minutes: number | null;
  duration_seconds?: number | null;
  distance_km: number | null;
  exercises: ReportWorkoutExercise[];
}
export type ReportSleepNight = Schemas["ReportSleepNight"];
export type ReportSleepSummary = Schemas["ReportSleepSummary"];
export interface ReportAssessment {
  questionnaire_key: string;
  label: string;
  taken_on: string;
  score: number;
  max_score: number;
  severity: string | null;
  interpretation: string | null;
}

export interface ReportImmunizationItem {
  vaccine_code: string;
  dose_number: number | null;
  given_on: string | null;
  provider: string | null;
  lot: string | null;
}

/** A cycle-based regimen in a physician report. A cycle the user flagged "Keep private"
 *  is filtered server-side and never reaches this shape. */
export interface ReportTreatment {
  regimen: string;
  status: string;
  started_on: string;
  cycle_length_days: number;
  cycles_planned: number | null;
  current_cycle: number | null;
  notes: string | null;
}

export interface ReportLifestyle {
  smoking_status: string | null;
  smoking_quit_date: string | null;
  smoke_free_days: number | null;
  cigarettes_per_day: number | null;
  smoking_years: number | null;
  alcohol_units_per_week: number | null;
}

export interface Report {
  member_name: string;
  generated_at: string;
  expires_at: string;
  sections: ReportSection[];
  window_days: number | null;
  measurement_window?: Schemas["MeasurementWindowOut"] | null;
  measurement_summaries?: Schemas["ReportOut"]["measurement_summaries"];
  profile: ReportProfile | null;
  records: ReportRecord[];
  measurements: ReportMeasurement[];
  measurement_excluded_unconvertible?: number;
  measurement_unavailable_reason?: string | null;
  /** Exact counts supplied only by a complete offline measurement dataset. */
  measurement_counts?: { total:number; included:number; excluded:number };
  /** False when the report holds BMI readings of someone under 18, whose BMI is never read
   *  against the adult bands. Set even when the profile section, and so the age, is off. */
  adult_bmi_bands?: boolean;
  labs: ReportLabPanel[];
  immunizations: ReportImmunizationItem[];
  hereditary: HereditaryRiskItem[];
  supplements: ReportSupplement[];
  treatments: ReportTreatment[];
  lifestyle: ReportLifestyle | null;
  nutrition: ReportNutritionDay[];
  exercise: ReportWorkout[];
  sleep: ReportSleepSummary | null;
  assessments: ReportAssessment[];
  documents: ReportDocument[];
  cycle: ReportCycleSummary | null;
  triggers: ReportTriggerPack[];
  // Art. 50 disclosure above the food diary; empty unless the window holds estimated rows.
  nutrition_note: string;
  // A shared hub, resolved live in egress mode (null when the link is not a hub share).
  hub?: HubShare | null;

}

// A saved report definition (person + sections + window) — the Reports builder's
// one-click reprint object; schedules re-send it by email as a fresh link.
// The review preview. The report is the same public-shaped payload a link serves.
export type ReportPreviewRequest = Schemas["ReportPreviewRequest"];
export interface ReportPreview extends Omit<Schemas["ReportPreviewOut"], "report"> {
  report: Report;
}

export interface ReportTemplate {
  id: string;
  member_id: string;
  name: string;
  sections: ReportSection[];
  window_days: number | null;
  created_at: string;
  // "doctor-v1", "legacy-safe-v1" or null (absent from older servers).
  selection_policy_version?: string | null;
}
export type ReportCadence = "weekly" | "fortnightly" | "monthly";
export interface ReportSchedule {
  id: string;
  template_id: string;
  member_id: string;
  template_name: string;
  recipient_email: string;
  cadence: ReportCadence;
  active: boolean;
  password_set: boolean;
  next_run_at: string;
  last_run_at: string | null;
  last_status: string;
  created_at: string;
  // Device-sealed schedules (ADR-0061): absent from older servers.
  sealed?: boolean;
  prepared_as_of?: string | null;
}

export type DocumentType = Schemas["DocumentType"];

export type ParseStatus = Schemas["ParseStatus"];

export interface DocumentCollection {
  id: string;
  member_id: string;
  name: string;
  document_type: DocumentType;
  collection_date: string | null;
  document_count: number;
  size_bytes: number;
  created_at: string;
  linked_record_ids: string[];
}

export interface DocumentCollectionDetail extends DocumentCollection {
  documents: DocumentMeta[];
}

// An async archive/backup/import job (worker-offloaded, for large families).
export interface ExportJob {
  id: string;
  kind: string; // archive | backup | import
  status: string; // pending | running | ready | failed | expired
  filename: string | null;
  byte_size: number | null;
  result: Record<string, number> | null;
  error: string | null;
  created_at: string;
  expires_at: string | null;
  // The imported person (if any) an archive import found matching its exporter's own
  // "self" — offered as "is this you?" (ClaimSelfDialog) once the import job is ready.
  suggested_self_member_id?: string | null;
  created_member_ids?: string[] | null;
}

export interface DocumentMeta {
  id: string;
  member_id: string;
  collection_id: string | null;
  filename: string;
  display_name?: Schemas["DocumentOut"]["display_name"];
  content_type: string;
  size_bytes: number;
  document_type: DocumentType;
  document_date: string | null;
  exclude_from_processing: boolean;
  parse_status: ParseStatus;
  extracted_count: number; // candidate readings the parser found (review via extract page)
  // When those readings were reviewed; null = still waiting (a re-parse clears it).
  extraction_reviewed_at?: string | null;
  extraction_review_method?: Schemas["DocumentOut"]["extraction_review_method"];
  extraction_review_version?: Schemas["DocumentOut"]["extraction_review_version"];
  created_at: string;
  linked_record_ids: string[];
  // User-applied folder tags (Tier-0 metadata, like the filename).
  tags: string[];
  // Malware-scan state of the stored file; only pending/blocked are not servable. Optional so
  // older fixtures and servers still type-check; a missing value is servable.
  scan_status?: ScanStatus;
  // False only for a metadata-only archive import: the original file was never received.
  // Optional for older servers/fixtures; treat anything but `false` as available.
  file_available?: Schemas["DocumentOut"]["file_available"];
}

export type EventType = Schemas["EventType"];
export type EventStatus = Schemas["EventStatus"];
export type RecurrenceUnit = Schemas["RecurrenceUnit"];

export type MetricType = Schemas["MetricType"];

export interface CalendarEvent {
  id: string;
  member_id: string;
  record_id: string | null;
  supplement_id?: string | null;
  treatment_cycle_id?: string | null;
  readonly exclude_from_processing?: boolean;
  event_type: EventType;
  is_reminder?: boolean;
  scheduled_for: string; // YYYY-MM-DD
  scheduled_time: string | null;
  timezone?: string | null; // IANA zone scheduled_time is in
  readonly reminder_due_at?: string | null; // UTC instant, resolved by the server
  readonly reminder_due_on?: string | null; // YYYY-MM-DD
  status: EventStatus;
  completed_on: string | null;
  recurrence_interval: number | null;
  recurrence_unit: RecurrenceUnit | null;
  recurrence_weekdays: string | null; // CSV of Mon=0..Sun=6
  recurrence_until: string | null; // YYYY-MM-DD
  recurrence_count: number | null;
  reminder_days_before: number;
  title: string;
  notes: string | null;
  location: string | null;
  metric_type: MetricType | null;
  custom_metric: string | null;
  // Set when event_type === "assessment" — which questionnaire the re-take reminder is for.
  questionnaire_key: string | null;
  created_at: string;
  document_id?: string | null;
  external_uid_hash?: string | null;
}

/** What a forwarded-email appointment proposal carries into the canonical event form
 *  (`AddEventDialog` `draft` / `onSubmitDraft`). Android/iOS pass an `EventCreate` draft. */
export interface EventDraft {
  member_id: string;
  scheduled_for: string; // YYYY-MM-DD
  scheduled_time: string | null; // HH:MM
  title: string | null;
  location: string | null;
}

export type ObservationSource = Schemas["ObservationSource"];

export type SourceKind = Schemas["app__models__measurement__SourceKind"];

export type HealthSource = Schemas["HealthSourceOut"];

export type MeasurementImportResult = Schemas["MeasurementImportResult"];
export type ImportIssue = Schemas["ImportIssue"];
// --- file-based health-data import: the two-phase preview → commit path + its history ---
// Server-owned ceilings, echoed on BOTH the preview and the history response so no client
// hardcodes a promise like "up to 25 MB" that a self-hoster's DM_MAX_UPLOAD_MB has moved.
export type ImportLimits = Schemas["ImportLimits"];
// One metric series inside a staged import, in its CANONICAL unit (post normalise_unit), so a
// lb/kg mis-parse is visible BEFORE commit rather than after.
export type ImportSeriesSummary = Schemas["ImportSeriesSummary"];
// A dry run: what committing this file WOULD do. Carries `staged` (would be written) and
// never `created` — nothing has been written when this is returned.
export type ImportPreview = Schemas["ImportPreviewOut"];
// One row of import history. Carries `created` (what WAS written) and `rejected_count` as a
// plain integer; never `staged` and never the itemised `rejected` list.
export type ImportRun = Schemas["ImportRunOut"];
export type ImportRunList = Schemas["ImportRunListOut"];

// Additive output seam pending contract generation. Keep status strings
// forward tolerant, like Android ApiModels.kt and iOS ApiModelsMeasurements.swift.
export type Measurement = Omit<Schemas["MeasurementOut"], "canonical_status"> & {
  canonical_value?: number | null;
  canonical_value2?: number | null;
  canonical_unit?: string | null;
  canonical_status?: string | null;
  canonical_version?: number | null;
};

/** `GET /measurements/index`: a person's last 90 days, or enough of them to name every series. */
export interface MeasurementIndex {
  complete: boolean;
  readings: Measurement[];
}
type MeasurementCounts = "n_total" | "excluded_unconvertible";
export type MeasurementDaily = Omit<Schemas["MeasurementDailyOut"], MeasurementCounts> &
  Partial<Pick<Schemas["MeasurementDailyOut"], MeasurementCounts>>;
// The /measurements/daily envelope: the buckets PLUS whether the aggregate cache may be
// drawn at all (see lib/rollup.ts canRenderBuckets).
export type MeasurementDailyResponse = Schemas["MeasurementDailyResponse"];
export type RollupCoverage = Schemas["RollupCoverage"];
// Window aggregates over EVERY reading — what reading-level statistics must be rendered
// from, since neither a bucket nor a `max_points` response can produce them honestly.
export type SeriesSummary = Omit<Schemas["SeriesSummaryOut"], MeasurementCounts> &
  Partial<Pick<Schemas["SeriesSummaryOut"], MeasurementCounts>>;
export type SeriesBand = Schemas["BandStat"];
// One time-of-day slot of the AGP day-overlay envelope.
export type AgpSlot = Schemas["AgpSlot"];
export type MeasurementReference = Schemas["MeasurementReferenceOut"];
export type MeasurementRefusal = Schemas["MeasurementRefusalOut"];
export type MetricBounds = Schemas["MetricBoundsOut"];
// A reading outside its metric's soft band, with the reason — the outlier review.
export type MeasurementOutlier = Schemas["OutlierOut"];

// A private daily diary entry (one per person per day). Never appears in reports,
// shares, or the assistant index.
export interface JournalEntry {
  id: string;
  member_id: string;
  entry_date: string;
  text: string;
  encrypted_text?: string | null;
  /** Set by this browser, never taken from the server: the sealed words were written for another
   *  journal, or before a seal named its journal. They are not shared, and stay as they were sealed. */
  sealed_elsewhere?: boolean;
  author_user_id?: string | null;
  mood: number | null; // 1 rough – 5 great
  tags: string[];
  // Linked condition/record ids — resolved to names client-side from the member's records.
  // Stored inside the encrypted payload, never a cleartext join.
  record_ids: string[];
  /** The entry's revision, sent back as `expected_updated_at`. An opaque string: parsing it to a
   * Date would drop its microseconds. */
  updated_at?: string | null;
  /** Saved, but it can't be opened: every content field above is empty (see
   * `JOURNAL_UNREADABLE_COPY`). */
  unreadable?: "damaged" | "locked" | null;
}

// One row per person, lazily created. drug_use_notes is the most sensitive field in
// the product — encrypted like everything AND never included in any report egress.
export interface SocialHistory {
  member_id: string;
  smoking_status: "never" | "former" | "current" | null;
  smoking_quit_date: string | null;
  cigarettes_per_day: number | null;
  smoking_years: number | null;
  alcohol_units_per_week: number | null;
  alcohol_notes: string | null;
  drug_use_notes: string | null;
  updated_at: string | null;
}

// A body-weight goal (adults only). The chart's target line stays MetricRange.target —
// the goal card keeps the two in sync on save.
export interface WeightGoal {
  member_id: string;
  target_value: number;
  unit: "kg" | "lb";
  start_value: number | null;
  start_date: string | null;
  target_date: string | null;
  active: boolean;
  updated_at: string | null;
}

export type MetricRange = Schemas["MetricRangeOut"];
export type MetricRangeFavorite = Schemas["MetricRangeFavorite"];
export type MetricRangeUpsert = Schemas["MetricRangeUpsert"];

export type DoseLog = Schemas["DoseLogOut"];
export type DoseLogCreate = Schemas["DoseLogCreate"];

// Clinical assessments (standardized questionnaires: PHQ-9, GAD-7, …). The
// catalog definitions are Tier-0 reference data the client renders; a completed
// assessment's answers + score are Tier-1. See app/services/questionnaire_catalog.py.
export type Assessment = Schemas["AssessmentOut"];
export type AssessmentCreate = Schemas["AssessmentCreate"];
export type QuestionnaireDef = Omit<Schemas["QuestionnaireDefOut"], "available_for_new"> & {
  available_for_new?: boolean;
};
export type QuestionnaireCatalog = Schemas["QuestionnaireCatalogOut"];
export type QuestionnaireQuestion = Schemas["QuestionnaireQuestionOut"];
export type QuestionnaireBand = Schemas["QuestionnaireBandOut"];
export type QuestionnaireOption = Schemas["QuestionnaireOptionOut"];
// Item-level risk rules + where to actually get help.
export type QuestionnaireItemFlag = Schemas["QuestionnaireItemFlagOut"];
export type AssessmentFlag = Schemas["AssessmentFlagOut"];
export type CrisisResources = Schemas["CrisisResourcesOut"];
export type CrisisLine = Schemas["CrisisLineOut"];
export type MeasurementAnnotation = Schemas["MeasurementAnnotationOut"];
export type MeasurementAnnotationCreate = Schemas["MeasurementAnnotationCreate"];

export type ResultFlag = Schemas["ResultFlag"];

export interface LabResult {
  id: string;
  analyte: string;
  value: number | null;
  value_text: string | null;
  unit: string | null;
  ref_low: number | null;
  ref_high: number | null;
  ref_text: string | null;
  /** Where the range came from: the report, typed by the person, or our suggestion accepted
   *  (`null` = no range, or a result saved before sources were recorded — never guessed).
   *  OPTIONAL because the offline viewer also renders archives written before the field existed. */
  ref_source?: RefSource | null;
  flag: ResultFlag;
  /** The flag the person recorded from the report (sent back as `flag` on save), else null. */
  report_flag?: ResultFlag | null;
  notes: string | null;
}

export interface LabPanel {
  id: string;
  member_id: string;
  document_id: string | null;
  panel_type: string;
  panel_name: string;
  collected_on: string; // YYYY-MM-DD
  fasting: boolean;
  source: ObservationSource;
  lab_name: string | null;
  notes: string | null;
  /** "Keep private" — excluded from reports/share links, /api/v1, the assistant and the
   *  caregiver overview, while staying fully visible in-app. OPTIONAL because the offline
   *  viewer also renders archives written before the field existed. */
  exclude_from_processing?: boolean;
  results: LabResult[];
  created_at: string;
}

export type LabTrendPoint = Schemas["LabTrendPoint"];

export interface AnalyteCatalogEntry {
  key: string;
  label: string;
  unit: string;
  ref_low: number | null;
  ref_high: number | null;
  category: string;
  loinc?: string;
}
export interface PanelCatalogEntry {
  key: string;
  label: string;
  analytes: string[];
}
export interface LabCatalog {
  analytes: AnalyteCatalogEntry[];
  panels: PanelCatalogEntry[];
}

// Travel-health catalog (curated Tier-0 reference data; served as a plain dict).
export interface TravelVaccine {
  code: string;
  name: string;
  requirement: "required" | "recommended" | "routine";
  note: string;
}
export interface TravelMedication {
  name: string;
  category: "malaria" | "travellers_diarrhoea" | "altitude";
  note: string;
}
export interface TravelDestination {
  key: string;
  name: string;
  region: string;
  vaccines: TravelVaccine[];
  medications: TravelMedication[];
  advice: string[];
}
export interface TravelCatalog {
  disclaimer: string;
  destinations: TravelDestination[];
}

export interface ReminderNotification {
  id: string;
  kind:
    | "reminder"
    | "family_history"
    | "teen_handover"
    | "link_request"
    | "link_confirmed"
    | "connection_accepted"
    | "connection_request"
    | "break_glass"
    // This family's keys changed / a family with emergency access here has new keys.
    | "key_change"
    | "emergency_key_change"
    | "support"
    | "adherence_drop"
    | "security"
    | "security_api_token"
    | "security_reset_hold"
    | "security_export"
    | "share_used"
    | "sharing_policy"
    | "session_reuse"
    | "twofa_enable"
    | "twofa_disable"
    | "twofa_reissue"
    | "moved_out"
    | "inbox"
    | "inbox_held"
    | "file_blocked"
    // A tracked regimen item is running low / has run out (supplement_id = the item, title = its name).
    | "supply_low"
    | "supply_out";
  member_id: string;
  member_name: string;
  due_on: string;
  read: boolean;
  // Reminder-only
  event_id: string | null;
  event_type: EventType | null;
  // For measurement reminders: which metric to log (drives the deep-link to a
  // pre-filled logging form).
  metric_type: MetricType | null;
  custom_metric: string | null;
  title: string | null;
  scheduled_for: string | null;
  scheduled_time: string | null;
  // family_history-only: condition was also shared (details in Family History)
  shared: boolean;
  // link_request / link_confirmed / connection_accepted: connection to deep-link to
  connection_id: string | null;
  link_id: string | null;
  // Set when event_type === "supplement" — drives the supplement-reminder dialog.
  supplement_id: string | null;
  // Set when event_type === "assessment" — which questionnaire to re-take (deep-links
  // to the assessments page's take flow for that instrument).
  questionnaire_key: string | null;
  // Set when event_type === "checkin" — the linked condition, so a tapped reminder opens
  // that condition hub's daily check-in.
  record_id: string | null;
  // support-only: the ticket an operator replied to (deep-links to /support?ticket=…).
  ticket_id: string | null;
  // inbox / inbox_held: the forwarded email this row deep-links to (/inbox/<id>). Optional so
  // older fixtures and servers without email in still type-check.
  inbound_message_id?: string | null;
  // file_blocked: the blocked document (null for a member photo); deep-links to it.
  document_id?: string | null;
  // supply_low / supply_out: which page the item lives on.
  regimen_kind?: "medication" | "supplement" | null;
}

export interface MemberLink {
  id: string;
  connection_id: string;
  status: "pending" | "confirmed" | "removed";
  a_family_id: string;
  a_member_id: string;
  a_member_name: string;
  b_family_id: string;
  b_member_id: string | null;
  b_member_name: string | null;
  // Proposer's suggested counterpart in the other unit (pre-fills confirm).
  suggested_member_id: string | null;
  suggested_member_name: string | null;
}

// A member of the *other* connected unit, offered so the proposer can pick /
// suggest who to link to (Tier-0 only).
export type LinkCandidate = Schemas["LinkCandidateOut"];

export interface ConnectedTreeRep {
  family_id: string;
  member_id: string;
  is_self: boolean;
  has_photo: boolean;
}
export interface ConnectedTreeNode {
  logical_id: string;
  display_name: string;
  sex: BiologicalSex | null;
  birth_year: number | null;
  is_deceased: boolean;
  degree: number | null;
  // Generation relative to the root (0 = your level; -1 parents; +1 children); drives
  // the connected-tree graph rows. null when not connected.
  generation: number | null;
  // Kinship label relative to the root (e.g. "Brother", "Sister-in-law",
  // "Father-in-law"); null when not derivable. Partners/in-laws carry a relation
  // even though their blood `degree` is null.
  relation: string | null;
  representations: ConnectedTreeRep[];
}
export interface ConnectedTreeEdge {
  from_logical_id: string;
  to_logical_id: string;
  relation_type: RelationType;
}
export interface ConnectedTree {
  root_logical_id: string;
  units: { family_id: string; name: string }[];
  nodes: ConnectedTreeNode[];
  edges: ConnectedTreeEdge[];
  // True when the server stopped at its linked-family budget — the tree is partial.
  truncated?: boolean;
}

export type Connection = Schemas["ConnectionOut"];

// --- AI assistant: persisted conversations (Tier-B). Hand-written until the backend
// contract is regenerated into api.gen.ts; reconcile against Schemas["..."] then. ---
export interface AssistantCitation {
  source: string;
  kind: string; // "record" | "document"
  source_id: string;
}
export interface AssistantMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations: AssistantCitation[];
  sent_at: string;
}
export interface AssistantThreadSummary {
  id: string;
  title: string;
  member_id: string | null;
  member_name: string | null;
  message_count: number;
  updated_at: string;
}
export interface AssistantThreadDetail {
  id: string;
  title: string;
  member_id: string | null;
  member_name: string | null;
  messages: AssistantMessage[];
}
