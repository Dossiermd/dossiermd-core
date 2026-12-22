/**
 * The row shape of every dataset an archive delivers — the types the sections are written
 * against.
 *
 * These are NOT guesses: `app/export/viewer.py` adapts each archive row into the `*Out`
 * schema the patient SPA's components already consume, and `tests/test_viewer_emit.py`
 * validates every shard row against that schema. So the base of each entry is
 * `Schemas["…Out"]` (generated from `openapi.json`), and the DELTAS below are the places
 * the archive genuinely differs.
 *
 * **Why the deltas can't be skipped.** A schema field with a `default` is REQUIRED in the
 * generated types (openapi-typescript treats "the server always fills it" as required),
 * but the archive is not the server: a field the API derives per request — a seat count, a
 * "taken today", a star — is simply not in the row. Typing it as present would make a
 * section render `undefined` with no compile error, so every such field is `Omit`-ed here.
 * Each list below was verified by dumping a real exported archive's shard rows and diffing
 * them against `web/src/lib/api.gen.ts` (all 41 archive datasets + `measurements_daily`,
 * including nested rows: lab results, workout exercises/sets, routine sets, plan days,
 * stand-test readings — those are complete).
 *
 * The deltas:
 *
 * * `members` carry `slug` / `photo_path` / `photo_content_type` (how the viewer reaches
 *   `photos/…` and `documents/<member id>/…`), and DON'T carry `user_id` (the login is about
 *   the account, not the person) or `has_photo` (use `photo_path`).
 * * `members` DON'T carry `journal_sealed` either — it is login state, derived per request
 *   from who is linked to the person now, not part of the record.
 * * `documents` carry `file_path` — the relative path of the real file inside the archive, or
 *   null when the archive holds no bytes for it (its `scan_status` was pending or blocked at
 *   export) — and DON'T carry `tags`, `extracted_count` or `extraction_reviewed_at` (parse-pipeline state;
 *   nothing offline can parse).
 * * `collections` DON'T carry `linked_record_ids` or `size_bytes` (both derived by a
 *   grouped query at request time; `document_count` IS filled by the emitter).
 * * `metric_ranges` DON'T carry `favorite` — starring a metric is a per-user preference,
 *   not part of the record.
 * * `supplements` carry the legacy `with_food` boolean, and none of the server-DERIVED
 *   fields (`taken_today`, `doses_today`, `course_complete`, `due_today`, `adherence_30d`,
 *   `adherence_availability` (live-only; the viewer works history out from the archive window),
 *   the reminder times): nothing offline can recompute "today", so they are absent rather
 *   than stale. Their `schedule` is missing from archives written before schedules existed.
 * * `food_entries` carry `position` (their order within a meal); `workouts` do NOT.
 * * `workouts` carry `route: null` — the decrypted GPS track is deliberately left out of
 *   the shards (it is the single biggest payload in an archive); `data/workouts.json`
 *   keeps it complete.
 *
 * IMPORT TYPES ONLY. Nothing in this module may pull web runtime code into the bundle.
 */
import type { DoseSchedule } from "@/lib/doseSchedule";
import type { EpisodeItem } from "@/lib/episodes";
import type { NewbornLogItem } from "@/lib/newborn";
import type { Schemas } from "@/lib/schema";
import type { TreatmentCycleItem } from "@/lib/treatment";
import type { MeasurementType, MetricType, SetType, WorkoutSession } from "@/lib/types";
import type { DatasetKey } from "./contract";

/** A tracked person, plus the folder their files live under. */
export type MemberRow = Omit<
  Schemas["FamilyMemberOut"],
  "user_id" | "has_photo" | "journal_sealed"
> & {
  /** A stable per-person slug. File paths are opaque instead:
   *  `photos/<member id>.<ext>`, `documents/<member id>/<document id>.<ext>`. */
  slug: string;
  /** Relative path of the exported profile photo, or null when they have none — this is
   *  also the archive's answer to "does this person have a photo?". */
  photo_path: string | null;
  photo_content_type: string | null;
  /** Additive archive-only: the exporter's byte-classified type for the file at `photo_path`. */
  photo_file_content_type?: string | null;
  /** Additive archive-only photo version (the stored photo's `updated_at`); absent in legacy archives. */
  photo_updated_at?: string | null;
  file_policy_version?: number;
  preview_kind?: string;
};

/** An uploaded file's metadata plus where the real bytes sit in the archive — null when
 *  the file was still being checked, or was removed by the check, at export. */
export type DocumentRow = Omit<
  Schemas["DocumentOut"],
  "tags" | "extracted_count" | "extraction_reviewed_at" | "scan_status" | "file_available"
> & {
  file_path: string | null;
  scan_status?: string | null;
  /** Emitter-derived: false when the archive carries no original (`file_path` null). */
  file_available?: boolean;
  /** Additive archive-only: the exporter's byte-classified type for the file at `file_path`. */
  file_content_type?: string | null;
  file_policy_version?: number;
  preview_kind?: string;
};

/** A study/folder of documents. `document_count` is filled by the emitter from the
 *  documents dataset; `size_bytes` is not exported. `linked_record_ids` rides newer
 *  archives; an older archive omits it, which reads as "no links", never a guess. */
export type CollectionRow = Omit<Schemas["CollectionOut"], "linked_record_ids" | "size_bytes"> & {
  linked_record_ids?: string[];
  /** Additive archive-only: a private file of this study was left out of the export. */
  files_left_out?: boolean;
};

/** A per-metric reference range. Whether the metric is starred is a nav preference. */
export type MetricRangeRow = Omit<Schemas["MetricRangeOut"], "favorite">;

/** A regimen item. `with_food` predates `intake_timing` and still rides old archives.
 *  `schedule` is the exporter's full dump of the effective schedule — every field present, so
 *  it is the hand-written `DoseSchedule`, not the contract's all-optional input shape — and is
 *  absent only from archives that predate it (`scheduleOf` then derives the legacy one).
 *  `supply` is the server's snapshot at export (null when untracked, absent from an older archive);
 *  `stock_events` is the supply ledger in ledger order, each entry in the unit it was recorded in
 *  (`unit` is absent only from an archive older than that — read it as the item's `supply.unit`). */
export type SupplementRow = Omit<
  Schemas["SupplementOut"],
  "taken_today" | "doses_today" | "course_complete" | "due_today" | "schedule" | "adherence_availability"
> & {
  with_food?: boolean;
  schedule?: DoseSchedule;
  stock_events?: { kind: Schemas["StockEventOut"]["kind"]; quantity: number; unit?: string; recorded_at: string }[];
};

/**
 * One diary entry; `position` orders it within its meal.
 *
 * `meal_photo_id` is a server-side id the archive deliberately does not carry: archived food
 * rows have no id at all, and a file:// page cannot resolve one anyway. The emitter writes the
 * archive-relative `meal_photo_path` instead, exactly like `members.photo_path`.
 */
export type FoodEntryRow = Omit<Schemas["FoodEntryOut"], "meal_photo_id"> & {
  position?: number;
  meal_photo_path?: string | null;
};

/** A logged workout. The GPS track never rides a shard — see the module comment. */
export type WorkoutRow = Omit<Schemas["WorkoutSessionOut"], "position"> & { route?: null };

/**
 * One aggregate bucket per (member, metric, custom metric, unit) × UTC day, derived by
 * the exporter (`daily_buckets` in `app/export/viewer.py`) and delivered ONLY as a shard
 * — there is no `data/measurements_daily.json`, because it is a cache of `measurements`,
 * not canon.
 *
 * Every number is EXACT for the day: `min`/`max` are the true extremes (so a wide chart
 * draws the real envelope rather than a smoothed mean), `total` makes cumulative metrics
 * add up, and `first`/`last` are the day's edge readings. This is NOT `MeasurementDailyOut`
 * (the live app's rollup row) — it has no `mean`, `grain` or `sd`, and reading-level
 * statistics must never be computed from it.
 */
export interface MeasurementDailyBucket {
  member_id: string;
  metric_type: MetricType;
  custom_metric: string | null;
  unit: string | null;
  /** YYYY-MM-DD, in UTC. */
  day: string;
  count: number;
  /** Schema-4 counts include observations retained outside calculations. */
  n_total?: number;
  excluded_unconvertible?: number;
  status?: "ready" | "custom" | "unconvertible";
  unavailable_reason?: string | null;
  total: number | null;
  min: number | null;
  max: number | null;
  first: number | null;
  last: number | null;
}

/** Every dataset key → the shape of one of its rows. */
export type PortabilityDisposition = "source_current_generation_identity_matched" | "source_current_basic" | "historical_retained" | "generation_verification_unavailable";
type PortableLink = { source: Schemas["SourceRef"]; ordinal: number };
export type PortableExplanationRow = {
  schema_version: 1; id: string; family_id: string; member_id: string;
  disposition: PortabilityDisposition;
  origin: { schema_version: 1; family_id: string; artifact_id: string; member_id: string; sources: PortableLink[]; disposition: PortabilityDisposition };
  request: { generation_identity: string | null; portable_origin: null; request: Omit<Schemas["ExplanationCreate"], "comparison"> & { comparison?: boolean };
    selected_block_ids: string[]; revisions: { source: Schemas["SourceRef"]; revision: string }[] };
  links: PortableLink[];
  result: Omit<Schemas["ExplanationResult"], "provenance"> & { provenance: (Schemas["GenerationProvenance"] & { generation_identity?: string | null }) | null };
};

/** A hub row as `data/hubs.json` carries it, adapted to `HubOut` by `viewer.py _adapt_hubs`:
 *  only REAL (customised or hidden) hubs are rows — a template hub nobody changed lives only
 *  in `hub_data`. */
export type HubRow = Schemas["HubOut"];

/** The windows the exporter resolves every visible hub over, anchored at export time (14D from
 *  newer archives; an older archive lacks it and its selector lists only the windows it carries). */
export type HubArchiveWindow = "14d" | "30d" | "90d" | "1y" | "all";

/** One hub resolved over one window — the layout plus the
 *  resolver's answer, points capped at 500 per series. No top-level `member_id`: the member
 *  scope reads `hub.member_id` (so `useMemberRows` must NOT be used for this dataset). */
export interface HubDataRow {
  hub: Schemas["HubOut"];
  window: HubArchiveWindow;
  data: Schemas["HubDataOut"];
}


/** Older archives predate the provenance and derived span fields. */
export type SleepRow = Omit<Schemas["SleepEntryOut"], "duration_basis" | "in_bed_min" | "legacy_duration_min"> &
  Partial<Pick<Schemas["SleepEntryOut"], "duration_basis" | "in_bed_min" | "legacy_duration_min">>;

/** Older archives predate record date precision: no `date_precision` reads as day when
 *  `occurred_on` is set, else unknown (`recordDateGroup` in `@/lib/records`). */
export type RecordRow = Omit<
  Schemas["RecordOut"],
  "date_precision" | "occurred_year" | "onset_age_years" | "onset_age_precision"
> & {
  date_precision?: "day" | "year" | "unknown" | null;
  occurred_year?: number | null;
  // Absent on older archives → unknown (`@/lib/recordOnset`); never a boot bump.
  onset_age_years?: number | null;
  onset_age_precision?: "years" | "approximate" | "unknown" | null;
};

export interface DatasetRows {
  record_explanations: PortableExplanationRow;
  members: MemberRow;
  relationships: Schemas["RelationshipOut"];
  records: RecordRow;
  measurements: Schemas["MeasurementOut"];
  metric_ranges: MetricRangeRow;
  cycle_preferences: Schemas["CyclePreferenceOut"];
  doses: Schemas["DoseLogOut"];
  episodes: EpisodeItem;
  care_providers: Schemas["CareProviderOut"];
  insurance_policies: Schemas["InsurancePolicyOut"];
  insurance_claims: Schemas["InsuranceClaimOut"];
  medical_expenses: Schemas["MedicalExpenseOut"];
  newborn_logs: NewbornLogItem;
  genetic_variants: Schemas["GeneticVariantOut"];
  treatment_cycles: TreatmentCycleItem;
  annotations: Schemas["MeasurementAnnotationOut"];
  assessments: Schemas["AssessmentOut"];
  daily_checkins: Schemas["DailyCheckinOut"];
  stand_tests: Schemas["StandTestOut"];
  events: Schemas["EventOut"];
  documents: DocumentRow;
  collections: CollectionRow;
  lab_panels: Schemas["LabPanelOut"];
  supplements: SupplementRow;
  supplement_intakes: Schemas["SupplementIntakeOut"];
  cycle_logs: Schemas["CycleLogOut"];
  workouts: WorkoutRow;
  workout_routines: Schemas["RoutineOut"];
  workout_plans: Schemas["WorkoutPlanOut"];
  sleep_entries: SleepRow;
  food_entries: FoodEntryRow;
  nutrition_goals: Schemas["NutritionGoalOut"];
  meal_presets: Schemas["MealPresetOut"];
  pregnancies: Schemas["PregnancyOut"];
  pregnancy_logs: Schemas["PregnancyLogOut"];
  immunizations: Schemas["ImmunizationOut"];
  journal_entries: Schemas["JournalEntryOut"];
  social_histories: Schemas["SocialHistoryOut"];
  // Empty rows may mean no submissions OR denied access; manifest.dataset_omissions
  // carries that distinction without changing the authorized answer/summary row shape.
  intake_submissions: Schemas["IntakeSubmissionOut"];
  weight_goals: Schemas["WeightGoalOut"];
  workout_goals: Schemas["WorkoutGoalOut"];
  hubs: HubRow;
  measurements_daily: MeasurementDailyBucket;
  hub_data: HubDataRow;
}

/** Rows keyed by dataset — what the report/search builders take. Every key optional: a
 *  caller passes only the datasets it has loaded. */
export type LoadedRows = { [K in DatasetKey]?: DatasetRows[K][] };

/** Datasets whose rows belong to one person. The rest are family-wide (routines, plans,
 *  meal presets) or per-person singletons keyed differently. Used by the member scope. */
export function hasMemberId(row: unknown): row is { member_id: string } {
  return typeof (row as { member_id?: unknown })?.member_id === "string";
}

/**
 * An archive workout row as the shape web's shared workout helpers expect.
 *
 * Every field is optional in the wire contract; the helpers assume the app's fully-populated
 * DTO, so the gaps are filled with the same defaults the API applies. The two casts are the
 * contract's plain `string` narrowing to the app's literal unions.
 *
 * Lives here rather than in a section because BOTH the report builder (`~/data/report`) and
 * every Exercise view cross this seam, and they must cross it identically.
 */
export function toWorkoutSession(row: WorkoutRow): WorkoutSession {
  return {
    id: row.id,
    member_id: row.member_id,
    performed_on: row.performed_on,
    activity_type: row.activity_type,
    status: row.status,
    started_at: row.started_at ?? null,
    ended_at: row.ended_at ?? null,
    source: row.source ?? "manual",
    source_app: row.source_app ?? null,
    external_id: row.external_id ?? null,
    elapsed_seconds: row.elapsed_seconds ?? null,
    avg_hr: row.avg_hr ?? null,
    max_hr: row.max_hr ?? null,
    calories: row.calories ?? null,
    tz_offset_min: row.tz_offset_min ?? null,
    // Not exported (see the module comment); nothing the shared helpers read depends on it.
    position: 0,
    title: row.title ?? null,
    notes: row.notes ?? null,
    // Attended-class metadata + the Tier-0 route SUMMARY. The track itself is never in a
    // shard (`route: null`, see the module comment), but the summary is what the cardio
    // views and `cardioPRs` actually read — dropping it would silently zero every PR.
    class_name: row.class_name ?? null,
    studio: row.studio ?? null,
    instructor: row.instructor ?? null,
    has_route: row.has_route ?? false,
    total_distance_m: row.total_distance_m ?? null,
    elevation_gain_m: row.elevation_gain_m ?? null,
    elevation_loss_m: row.elevation_loss_m ?? null,
    moving_seconds: row.moving_seconds ?? null,
    break_count: row.break_count ?? null,
    route: null,
    exercises: (row.exercises ?? []).map((ex) => ({
      id: ex.id,
      catalog_item_id: ex.catalog_item_id ?? null,
      name: ex.name,
      measurement_type: (ex.measurement_type ?? "weight_reps") as MeasurementType,
      superset_group: ex.superset_group ?? null,
      rest_seconds: ex.rest_seconds ?? null,
      note: ex.note ?? null,
      sets: (ex.sets ?? []).map((s) => ({
        id: s.id,
        set_type: (s.set_type ?? "working") as SetType,
        completed: s.completed ?? true,
        weight: s.weight ?? null,
        reps: s.reps ?? null,
        distance_m: s.distance_m ?? null,
        duration_seconds: s.duration_seconds ?? null,
        rpe: s.rpe ?? null,
        rir: s.rir ?? null,
        note: s.note ?? null,
      })),
    })),
    // Augmented onto WorkoutSession by `@/lib/workouts` — a retrospective log's stated
    // length, and the value `sessionDurationMinutes` prefers when there is no live span.
    duration_min: row.duration_min ?? null,
  };
}
