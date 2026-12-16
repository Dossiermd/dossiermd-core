/**
 * Turning `fixtures/` into the files a real archive carries — the ONE Node-side port of
 * `app/export/viewer.py`.
 *
 * Two scripts need this and neither may own a second spelling of it:
 *
 *   * `build-fixture-shards.mjs` writes `dev-data/`, the fake unzipped archive `npm run dev`
 *     serves as its public dir.
 *   * `assemble-fixture-archive.mjs` writes `.e2e-archive/`, a COMPLETE unzipped archive the
 *     Playwright suite opens over `file://` exactly as a person would.
 *
 * `app/export/viewer.py` is the authoritative emitter; everything here mirrors it —
 * the delivery wrapper, the escaping, the shard naming, the dataset index, the boot payload,
 * and the order the datasets are indexed in. If the emitter's format changes, change it HERE
 * too: the point of both scripts is that they exercise the real protocol, not a convenient
 * approximation.
 */
import { copyFileSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

// The shared fixture-clock contract, pinned identically in `web/e2e/tests/file-safety-helpers.ts`
// for the owner browser corpus. The standing `fixtures/` archive keeps its own fixed export instant
// (`manifest.json` `created_at`), which every "as of the export" view and test is anchored to.
export const FIXTURE_NOW_ISO = "2026-10-16T12:00:00Z";
export const PHOTO_A_VERSION = FIXTURE_NOW_ISO;
export const PHOTO_B_VERSION = "2026-10-16T12:00:01Z";
export const ARCHIVE_CREATED_AT = FIXTURE_NOW_ISO;
export const FIXTURE_FILE_POLICY_VERSION = 1;
export const ZIP_FIXTURE_TIMESTAMP = [2026, 10, 16, 12, 0, 0];
export const ROOT = fileURLToPath(new URL("..", import.meta.url));
const FIXTURES = join(ROOT, "fixtures");
/** The committed viewer build the exporter copies into every archive. */
export const ASSETS = join(ROOT, "../app/export/viewer_assets");

/**
 * The order the exporter indexes datasets in: `VIEWER_DATASETS` in `app/export/viewer.py`
 * (itself `_DATA_KEYS` in `portable.py`, mirrored as `ARCHIVE_DATASET_KEYS` in
 * `src/data/contract.ts`), with each derived dataset emitted right after the one it is
 * derived from — `measurements_daily` follows `measurements`, as `emit_viewer_payload` writes
 * it. Nothing READS the boot index in order, but a fixture archive that indexes its datasets
 * in a different order from every real one is a difference waiting to be mistaken for a bug.
 *
 * {@link readFixtures} asserts this list is exactly the fixture directory's contents, so a new
 * fixture file can't be silently ignored (and a stale key here can't silently ask for a file
 * that isn't there).
 */
const DATASET_ORDER = [
  "record_explanations",
  "members",
  "relationships",
  "records",
  "measurements",
  "measurements_daily",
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
  "hub_data",
];

/** Mirrors VIEWER_DATASET_KEYS in `src/data/contract.ts`: derived on the way out and
 *  delivered as shards only — so they are not part of the archive's `data/` counts. */
const VIEWER_ONLY_KEYS = new Set(["measurements_daily", "hub_data"]);

/** Which field each sharded dataset is ordered by — the exporter records a span per shard so
 *  the viewer can load only the files a chart window crosses (`_shard_rows(span_field=…)`). */
const SPAN_FIELDS = { measurements: "measured_at", measurements_daily: "day" };

/**
 * The order the exporter puts a dataset's rows in BEFORE it shards them.
 *
 * `emit_viewer_payload` sorts `measurements` series-then-time so each shard covers one
 * contiguous span the viewer can accept or skip whole, and `daily_buckets` returns its
 * buckets in group-key order for the same reason. Everything else ships in the order the
 * export read it.
 *
 * This is not cosmetic. The span index in boot is only useful because the rows behind it are
 * contiguous, so a fixture archive that shipped them unsorted would exercise a shard layout
 * no real export produces — and any section that reads readings in arrival order rather than
 * sorting them would look right here and wrong in an actual archive.
 */
const SORT_KEYS = {
  measurements: (row) => [
    String(row.member_id),
    String(row.metric_type),
    row.custom_metric || "",
    String(row.measured_at),
  ],
  measurements_daily: (row) => [
    String(row.member_id),
    String(row.metric_type),
    row.custom_metric || "",
    String(row.unit || ""),
    row.day,
  ],
};

/** Python's tuple comparison, element by element — never a joined string, whose separator a
 *  value could contain and so reorder. */
function byKey(keyOf) {
  return (a, b) => {
    const left = keyOf(a);
    const right = keyOf(b);
    for (let i = 0; i < left.length; i += 1) {
      if (left[i] < right[i]) return -1;
      if (left[i] > right[i]) return 1;
    }
    return 0;
  };
}

/**
 * Compact, ASCII-only JSON with `</` and `<!--` escaped.
 *
 * The browser's HTML tokenizer sees these bytes before the JS parser does, so a value
 * containing `</script>` would end the script; ASCII-only additionally neutralises
 * U+2028/U+2029, which are line terminators in JavaScript but legal inside a JSON string.
 * Both escapes survive JS string parsing unchanged. Same rules, same order, as
 * `viewer.py _statement` over `json.dumps(..., ensure_ascii=True)`.
 */
function payload(value) {
  return JSON.stringify(value)
    .replace(/[\u0080-\uffff]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`)
    .replace(/<\//g, "<\\/")
    .replace(/<!--/g, "<\\!--");
}

/** One shard file's whole contents: a single classic-script statement pushing `value` onto
 *  the delivery queue `index.html` primes before any script runs. */
export function statement(key, part, value) {
  return (
    "window.__DMD_DELIVER__=window.__DMD_DELIVER__||[];" +
    `window.__DMD_DELIVER__.push([${JSON.stringify(key)},${part},${payload(value)}]);`
  );
}

/** Write `body` at `relative` under `outDir`, creating the folders it needs. */
export function writeInto(outDir, relative, body) {
  const path = join(outDir, relative);
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, body);
}

/** Copy `from` to `relative` under `outDir`, creating the folders it needs. */
function copyInto(outDir, relative, from) {
  const path = join(outDir, relative);
  mkdirSync(dirname(path), { recursive: true });
  copyFileSync(from, path);
}

/** Every fixture dataset's rows (in emitter order), plus the manifest and the previews. */
// Defaults to the exporter's SCHEMA_VERSION (app/export/portable.py); canonical lanes exist from schema 4.
export function readFixtures({ schemaVersion = 6, clinical = false } = {}) {
  const files = readdirSync(FIXTURES)
    .filter((name) => name.endsWith(".json"))
    .map((name) => name.slice(0, -".json".length))
    .filter((key) => key !== "manifest" && key !== "previews");
  const missing = files.filter((key) => !DATASET_ORDER.includes(key));
  const stale = DATASET_ORDER.filter((key) => !files.includes(key));
  if (missing.length || stale.length) {
    throw new Error(
      `fixtures/ and DATASET_ORDER disagree — unlisted fixture(s): [${missing}], ` +
        `listed but absent: [${stale}]. Update DATASET_ORDER in scripts/fixture-archive.mjs.`,
    );
  }
  const read = (name) => JSON.parse(readFileSync(join(FIXTURES, `${name}.json`), "utf8"));
  const rowsByKey = Object.fromEntries(
    DATASET_ORDER.map((key) => {
      const rows = read(key);
      // The fixture FILES stay as they are — hand-ordered for reading. What the archive
      // carries is the exporter's order, applied here on the way out.
      return [key, SORT_KEYS[key] ? [...rows].sort(byKey(SORT_KEYS[key])) : rows];
    }),
  );
  const manifest = read("manifest");
  manifest.schema_version = schemaVersion;
  if (schemaVersion >= 4) {
    const registry = JSON.parse(readFileSync(join(ROOT,"../tests/fixtures/measurement_registry_v1.json"),"utf8"));
    manifest.measurement_units = registry;
    // The base fixtures are already in canonical units. Refuse drift instead of creating
    // a second conversion implementation just for the Node fixture pipeline.
    rowsByKey.measurements = rowsByKey.measurements.map(row => {
      const definition = registry.metrics[row.metric_type];
      if (!definition || row.unit !== definition.canonical_unit) throw new Error("fixture measurement requires explicit canonical lanes");
      return { ...row, canonical_value: row.value, canonical_value2: row.value2,
        canonical_unit: definition.canonical_unit, canonical_status: "ready", canonical_version: 1 };
    });
    rowsByKey.measurements_daily = rowsByKey.measurements_daily.map(row => ({ ...row,
      n_total: row.count, excluded_unconvertible: 0, status: "ready", unavailable_reason: null }));
  }
  if (clinical) {
    const oracle = JSON.parse(readFileSync(join(ROOT,"../tests/fixtures/clinical_correctness.json"),"utf8"));
    const base = rowsByKey.measurements[0];
    manifest.created_at = oracle.as_of;
    rowsByKey.measurements = oracle.readings.map((r,i) => ({ ...base, id: `clinical-${i}`,
      metric_type: "blood_glucose", custom_metric: null, measured_at: r.measured_at,
      value: r.value, value2: null, unit: r.unit, notes: "Fictional canonical archive fixture",
      ...(schemaVersion >= 4 ? { canonical_value: r.expected_canonical_value, canonical_value2: null,
        canonical_unit: "mmol/L", canonical_status: "ready", canonical_version: 1 } : {}),
    }));
    rowsByKey.measurements.push({ ...rowsByKey.measurements[0], id: "clinical-excluded", unit: "cups", value: 999,
      measured_at: "2026-10-16T10:00:30+01:00",
      ...(schemaVersion >= 4 ? { canonical_value: null, canonical_value2: null, canonical_unit: null,
        canonical_status: "unconvertible", canonical_version: 1 } : {}),
    });
    rowsByKey.measurements_daily = [{ member_id: base.member_id, metric_type: "blood_glucose", custom_metric: null,
      unit: "mmol/L", day: "2026-10-16", count: 5, total: 37.9, min: 3.9, max: 12, first: 3.9, last: 12,
      ...(schemaVersion >= 4 ? { n_total: 6, excluded_unconvertible: 1, status: "ready", unavailable_reason: null } : {}),
    }];
  }
  return { rowsByKey, manifest, previews: read("previews") };
}

/**
 * The boot index entry for every dataset, and the shard file each one's rows go in.
 *
 * The fixtures are far under the exporter's 4 MiB shard budget, so a real multi-part split
 * isn't reproduced: one file per non-empty dataset, part 0. (The loader's multi-part handling
 * is covered by its unit tests, which can build any number of parts.)
 */
export function buildDatasets(rowsByKey) {
  return DATASET_ORDER.map((key) => {
    const rows = rowsByKey[key];
    const entry = { key, rows: rows.length, files: [] };
    const field = SPAN_FIELDS[key];
    if (field) entry.spans = [];
    if (rows.length === 0) return entry;
    const file = `${key}-000.js`;
    entry.files.push(file);
    if (field) {
      const stamps = rows
        .map((row) => row[field])
        .filter((value) => typeof value === "string")
        .sort();
      // A shard the exporter couldn't bound contributes NO span (`_shard_rows` appends one
      // only when it saw both ends) — which the loader reads as "load everything", the safe
      // answer. Writing a half-filled span instead would claim a bound that isn't known.
      if (stamps.length > 0) {
        entry.spans.push({ file, start: stamps[0], end: stamps[stamps.length - 1] });
      }
    }
    return entry;
  });
}

/**
 * The boot payload, derived from the data that was just written — exactly as
 * `emit_viewer_payload` derives it.
 *
 * `manifest.counts` is DERIVED here too, so a fixture edit can never leave the manifest
 * claiming a number that isn't there. Only the ARCHIVE datasets are counted: `counts`
 * describes `data/`, and a viewer-derived dataset has no file there.
 */
export function buildBoot({ rowsByKey, manifest, previews, datasets }) {
  const counts = Object.fromEntries(
    DATASET_ORDER.filter((key) => !VIEWER_ONLY_KEYS.has(key)).map((key) => [
      key,
      rowsByKey[key].length,
    ]),
  );
  counts.photos = rowsByKey.members.filter((m) => m.photo_path).length;

  // Key ORDER matters here, even though no consumer reads it: `_build_manifest` puts `counts`
  // straight after `viewer` and `build_portable_archive` appends `viewer_context` last, so
  // spreading `counts` onto the end would give the fixture archive a manifest no real export
  // writes. Insert it where the exporter does and leave every other key where it was.
  const withCounts = {};
  for (const [key, value] of Object.entries(manifest)) {
    withCounts[key] = value;
    if (key === "viewer") withCounts.counts = counts;
  }
  if (!("counts" in withCounts)) withCounts.counts = counts;

  // A starred hub whose record isn't in the archive simply isn't offered (viewer.py
  // `_favorite_hub_titles`) — the fixture context stars one real record and one stale id.
  const titles = Object.fromEntries(rowsByKey.records.map((r) => [r.id, r.title]));
  for (const row of rowsByKey.hub_data) {
    titles[row.hub.id] ??= row.hub.title;
  }
  const favoriteHubTitles = Object.fromEntries(
    (withCounts.viewer_context?.favorite_hubs ?? [])
      .filter((id) => id in titles)
      .map((id) => [id, titles[id]]),
  );

  return {
    manifest: withCounts,
    boot: {
      // Must match `viewer/src/data/contract.ts` BOOT_PROTOCOL and `app/export/viewer.py`
      // BOOT_PROTOCOL — a bump self-announces via e2e failure, but fixing it here first
      // saves the hour of figuring out why.
      boot_protocol: 1,
      manifest: withCounts,
      viewer_context: withCounts.viewer_context ?? null,
      favorite_hub_titles: favoriteHubTitles,
      datasets,
      previews,
      ...(withCounts.measurement_units ? { measurement_units: withCounts.measurement_units } : {}),
    },
  };
}

/**
 * `viewer/data/` — one shard file per non-empty dataset, then boot.
 *
 * Boot is written LAST, exactly as the exporter writes it: it is the file that says what
 * exists, so a half-written archive has no boot payload and reports itself broken instead of
 * half-rendering.
 */
export function writeViewerData(outDir, { rowsByKey, datasets, boot }) {
  for (const entry of datasets) {
    if (entry.files.length === 0) continue;
    writeInto(outDir, `viewer/data/${entry.files[0]}`, statement(entry.key, 0, {
      rows: rowsByKey[entry.key],
    }));
  }
  writeInto(outDir, "viewer/data/boot.js", statement("boot", 0, boot));
}

/**
 * The files the rows point at: profile photos, the raw documents, and the pre-rendered
 * previews. Each row's own path is used VERBATIM — the same rule `DocumentPreview` follows,
 * so a mismatch between the two spellings is impossible rather than merely unlikely.
 */
export function copyArchiveFiles(outDir, { rowsByKey, previews }) {
  const source = (filename) =>
    filename.toLowerCase().endsWith(".dcm")
      ? join(ROOT, "../tests/fixtures/file_safety/control.dcm")
      : join(FIXTURES, "files", filename.toLowerCase().endsWith(".pdf") ? "report.pdf" : "document.png");
  for (const member of rowsByKey.members) {
    if (member.photo_path) copyInto(outDir, member.photo_path, join(FIXTURES, "files", "photo.png"));
  }
  for (const doc of rowsByKey.documents) {
    if (doc.file_path) copyInto(outDir, doc.file_path, source(doc.filename));
  }
  for (const preview of Object.values(previews)) {
    if (preview.path) copyInto(outDir, preview.path, join(FIXTURES, "files", "preview.png"));
  }
}

/** What the two callers print when they're done. */
export function summarise(datasets) {
  return (
    `${datasets.filter((d) => d.files.length).length} shards, ` +
    `${datasets.reduce((n, d) => n + d.rows, 0)} rows`
  );
}
