// Portable schema 5 carries inherited hub privacy; schema 3/4 remain readable. Missing ancestry is restricted, never a live permission.
/**
 * The archive ↔ viewer boot contract.
 *
 * MIRRORS `app/export/viewer.py` — that module is the authoritative implementation (it
 * writes the files this describes); everything here must match it byte-for-byte in shape:
 * the delivery wrapper, the boot payload's keys, the shard file naming, and the dataset
 * key set. When you change one side, change the other in the same unit of work.
 *
 * How an archive delivers its data (no `fetch` is possible from `file://`, so every data
 * file is a classic script the page loads with `<script defer>`):
 *
 *   index.html primes  window.__DMD_DELIVER__ = window.__DMD_DELIVER__ || [];
 *   each data file is  window.__DMD_DELIVER__.push(["<key>", <part>, <payload>]);
 *
 * `viewer/data/boot.js` pushes key `"boot"` part `0` with the {@link BootPayload}; every
 * other file is `viewer/data/<key>-NNN.js` pushing `{rows: [...]}` for that dataset's
 * part NNN. Parts concatenate in NNN order; an empty dataset has `files: []` and ships no
 * file at all. Boot is written LAST by the exporter, so a truncated archive has no boot
 * payload and reports itself broken instead of half-rendering.
 *
 * `BOOT_PROTOCOL` versions that shape. The viewer refuses to render an archive whose
 * protocol it does not understand, and the number is stamped into `viewer-manifest.json`
 * at build time so the exporter can assert the two sides agree. Bump it only for a
 * BREAKING change.
 *
 * This module deliberately stays DEPENDENCY-FREE — not even a type-only import —
 * because `vite.config.ts` imports it directly at build time (see build/plugins.ts).
 * Row types live in `./datasets.ts`, which may import.
 */
export const BOOT_PROTOCOL = 1;

/**
 * The archive's own datasets — one per `data/<key>.json`. Copy of `_DATA_KEYS` in
 * `app/export/portable.py` (and therefore of `VIEWER_DATASETS` in `app/export/viewer.py`,
 * which the backend drift-tests against it), in the same order.
 */
export const ARCHIVE_DATASET_KEYS = [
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
] as const;

/**
 * Datasets DERIVED on the way out rather than exported: not in `data/`, shards only.
 * `measurements_daily` is one bucket per (member, metric, custom metric, unit) × UTC day
 * — the grain a multi-year chart reads instead of every reading. `hub_data` is every visible
 * hub resolved over 30D / 90D / 1Y / All at export time.
 */
export const VIEWER_DATASET_KEYS = ["measurements_daily", "hub_data"] as const;

export const DATASET_KEYS = [...ARCHIVE_DATASET_KEYS, ...VIEWER_DATASET_KEYS] as const;

export type ArchiveDatasetKey = (typeof ARCHIVE_DATASET_KEYS)[number];
export type DatasetKey = (typeof DATASET_KEYS)[number];

/** One shard file's coverage of the dataset's sort field (`measured_at`, `day`, …), so a
 *  chart window can load only the files it actually crosses. Present only for datasets the
 *  exporter sorted; may cover FEWER files than `files` lists (a shard whose rows all had a
 *  null/blank field contributes no span) — treat an incomplete list as "load everything". */
export interface DatasetSpan {
  file: string;
  start: string;
  end: string;
}

/** Boot's index entry for one dataset: how many rows it has and which files carry them. */
export interface DatasetIndexEntry {
  key: string;
  rows: number;
  files: string[];
  spans?: DatasetSpan[];
}

/** A document's pre-rendered preview image, or the reason there isn't one (an unsupported
 *  transfer syntax, a file too large, a missing decoder). Never assume `path` is there. */
export type PreviewEntry = { path: string; w: number; h: number } | { skipped: string };

/** The exporting user's account-level rendering prefs (Tier-0; see
 *  `app/services/viewer_context.py`). */
export interface ViewerContextUser {
  display_name: string;
  role: string | null;
  unit_system: "metric" | "imperial" | null;
  timezone: string | null;
  temperature_unit: "c" | "f" | null;
  country: string | null;
  /** Null = Automatic; absent in an archive written before context version 2. */
  date_style?: "auto" | "dmy" | "mdy" | "ymd" | "long" | null;
  time_style?: "auto" | "h12" | "h24" | null;
}

/**
 * The feature-toggle snapshot taken at EXPORT time — what the exporting user could see
 * then, not what any flag says now. Mirrors `app/services/viewer_context.py`.
 *
 * The show rule (the whole point of the snapshot):
 * `(flags[key] ?? true) && !hidden_features.includes(key)`. A `null` context means no
 * signed-in requester (a CLI/operator archive, a legacy export) — show everything. Data is
 * never dropped from an archive on account of this; the context only gates what renders.
 */
export interface ViewerContext {
  version: number;
  captured_at: string;
  user: ViewerContextUser;
  flags: Record<string, boolean>;
  hidden_features: string[];
  favorite_hubs: string[];
  usage: {
    members_used: number;
    member_seats: number | null;
    users_used: number;
    user_seats: number | null;
  };
  family_settings: {
    nutrition_units: string;
    preferred_taxonomy: string;
    hide_past_reminders: boolean;
  };
}

/** `manifest.json` — the archive's own header (`_build_manifest` in portable.py). */
/** Optional snapshots; unknown versions stay opaque until a versioned reader supports them.
 * Mirrors the optional boot metadata in app/export/viewer.py. */
export interface MeasurementUnitsDescriptor {
  registry_version: number;
  /** Opaque until the viewer validates the version and coefficient entries. */
  metrics?: Record<string, unknown>;
}

/** From `app/export/measurement_policy.py`: the serialisable resolved policy,
 * described structurally so this module stays dependency-free. Versions are checked at runtime
 * (`~/data/measurementSummary` `archivePolicies` / `reduceSummaryReadings`). */
export interface ArchivePolicyBand {
  key: string;
  unit: string;
  lo?: number | null;
  hi?: number | null;
  lo_inclusive?: boolean;
  hi_inclusive?: boolean;
}

type PolicyEdge = "low" | "high" | "target" | "value2_low" | "value2_high";

export interface ArchiveResolvedPolicy {
  policy_version: number;
  canonical_version: number;
  resolved_range: {
    unit: string | null;
    low?: number | null;
    high?: number | null;
    target?: number | null;
    value2_low?: number | null;
    value2_high?: number | null;
    sources: Record<PolicyEdge, string>;
    states: Record<PolicyEdge, "available" | "absent" | "unavailable">;
    lo_inclusive?: boolean;
    hi_inclusive?: boolean;
    lo2_inclusive?: boolean;
    hi2_inclusive?: boolean;
    label: string;
  };
  /** The live app's proposal for components the person has not set. NEVER archived (the read-only
   * viewer cannot act on it), so an archive carries `null`/absent here; the viewer ignores it. */
  suggested_range?: ArchiveResolvedPolicy["resolved_range"] | null;
  cumulative: boolean;
  sparse_readings: number;
  prompts: { code: string; text: string; action: string }[];
  suppressed: { feature: string; reason: string; component?: string | null; message?: string | null }[];
  consensus_bands: Record<string, ArchivePolicyBand[]>;
}

/** One series' policy in one scope: `app` (the owner's) or `report` (egress-neutralised). */
export interface ResolvedMeasurementPolicySnapshot {
  member_id: string;
  metric_type: string;
  custom_metric: string | null;
  unit: string | null;
  policy: ArchiveResolvedPolicy;
}

export interface ResolvedMeasurementRangesV1 {
  policy_version: 1;
  generated_at: string;
  app: ResolvedMeasurementPolicySnapshot[];
  report: ResolvedMeasurementPolicySnapshot[];
}

export interface MeasurementMetadata {
  measurement_units?: MeasurementUnitsDescriptor;
  measurement_policy_version?: number;
  resolved_measurement_ranges?: unknown;
  urgent_resources?: unknown;
  nutrient_reference?: unknown;
}

/** The family owner's country, zone and styles, carried only by an archive with no exporting user
 *  (`viewer_context` null: a CLI or operator export) so its dates still read the account's way. */
export type ArchiveDisplayFormat = Pick<ViewerContextUser, "country" | "timezone" | "date_style" | "time_style">;

export interface UnreadableDay {
  dataset: "journal_entries" | "cycle_logs";
  member_id: string;
  date: string;
  reason: "damaged" | "locked";
  private: boolean;
  person: string;
}

export interface ArchiveManifest extends MeasurementMetadata {
  /** Additive file classifier attestation; absent in legacy archives. Boot protocol is unchanged. */
  file_policy_version?: number;
  dataset_omissions?: Partial<Record<ArchiveDatasetKey, "not_authorized">>;
  /** Journal and cycle days the export had to leave out, because their stored entry doesn't open.
   *  The loader lists each as a day without content (`leftOutRows`). */
  unreadable_days?: UnreadableDay[];
  explanation_notices?: { generation_verification_unavailable: number };
  format: string;
  schema_version: number;
  application: string;
  created_at: string;
  family: { id: string; name: string };
  viewer?: { version: string; boot_protocol: number };
  counts: Record<string, number>;
  layout?: Record<string, string>;
  viewer_context?: ViewerContext | null;
  display_format?: ArchiveDisplayFormat | null;
}

/** The payload `viewer/data/boot.js` delivers — everything the app needs before it can
 *  decide what to render, and the index of every shard file it may later load. */
export interface BootPayload extends MeasurementMetadata {
  boot_protocol: number;
  manifest: ArchiveManifest;
  viewer_context: ViewerContext | null;
  /** Hub id (or legacy record id) → title, for stars this archive can actually open. */
  favorite_hub_titles: Record<string, string>;
  datasets: DatasetIndexEntry[];
  /** Document id → its preview image, or why there is none. */
  previews: Record<string, PreviewEntry>;
}

/** What every data file pushes: `[key, part, payload]`. */
export type DeliverEntry = [string, number, unknown];

/** A non-boot shard's payload. */
export interface ShardPayload {
  rows: unknown[];
}

export const BOOT_KEY = "boot";

/** Where shard files live inside the archive, relative to `index.html`. NEVER absolute:
 *  the archive is opened from an arbitrary folder on disk. */
export const DATA_DIR = "viewer/data/";
