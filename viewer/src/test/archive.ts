/**
 * Test-side stand-in for an opened archive.
 *
 * jsdom never executes an injected `<script>`, so tests deliver rows the way the real
 * files would — by calling `ingest(["<key>", part, payload])` — instead of pretending the
 * loader has some other entry point. Everything here builds the SAME payloads
 * `app/export/viewer.py` writes.
 */
import {
  ARCHIVE_DATASET_KEYS,
  BOOT_PROTOCOL,
  type BootPayload,
  type DatasetIndexEntry,
  type DatasetKey,
} from "~/data/contract";
import { ingest, resetLoader } from "~/data/loader";
import { resetStore } from "~/data/store";
import { FIXTURES, FIXTURE_MANIFEST, FIXTURE_PREVIEWS } from "./fixtures";
import registry from "../../../tests/fixtures/measurement_registry_v1.json";
import type { DatasetRows } from "~/data/datasets";
import { archiveMeasurement } from "~/data/measurement";
import { MEASUREMENT_REGISTRY_V1 } from "@/lib/units";
import type { Measurement } from "@/lib/types";

export function canonicalFixtureMeasurement(m: Measurement): DatasetRows["measurements"] {
  const lane = archiveMeasurement(m, { schema: 3, status: "recomputed", registry: MEASUREMENT_REGISTRY_V1 });
  return { ...m, canonical_value: lane?.canonical_value ?? null, canonical_value2: lane?.canonical_value2 ?? null,
    canonical_unit: lane?.canonical_unit ?? null, canonical_version: 1,
    canonical_status: lane ? m.metric_type === "other" ? "custom" : "ready" : "unconvertible" };
}

export function canonicalFixtureBoot(overrides: Partial<BootPayload> = {}, empty: ReadonlySet<string> = new Set()): BootPayload {
  const boot = fixtureBoot(overrides, empty);
  return { ...boot, manifest: { ...boot.manifest, schema_version: 4, measurement_units: registry } };
}

export function deliverCanonicalFixtureArchive(overrides: Partial<BootPayload> = {}, empty: readonly string[] = []): void {
  const skip = new Set(empty);
  ingest(["boot", 0, canonicalFixtureBoot(overrides, skip)]);
  for (const [key, rows] of Object.entries(FIXTURES)) {
    if (rows.length && !skip.has(key)) ingest([key, 0, { rows: key === "measurements" ? FIXTURES.measurements.map(canonicalFixtureMeasurement) : rows }]);
  }
}

/**
 * Boot as the fixture archive would deliver it: one shard file per non-empty dataset.
 *
 * `empty` names datasets this archive simply HAS none of — an export writes them with
 * `files: []` and a count of 0, which is exactly what a section's empty state must be tested
 * against (a missing dataset, not a broken one).
 */
export function fixtureBoot(
  overrides: Partial<BootPayload> = {},
  empty: ReadonlySet<string> = new Set(),
): BootPayload {
  const datasets: DatasetIndexEntry[] = Object.entries(FIXTURES).map(([key, rows]) => ({
    key,
    rows: empty.has(key) ? 0 : rows.length,
    files: rows.length && !empty.has(key) ? [`${key}-000.js`] : [],
  }));
  // Counts are DERIVED here exactly as the exporter derives them (`_build_manifest`: one
  // entry per ARCHIVE dataset — the viewer-only ones aren't in `data/` — plus photos), so a
  // manifest in a test can never claim a number the rows don't support, and the sections
  // that render counts see a realistic payload.
  const counts: Record<string, number> = Object.fromEntries(
    ARCHIVE_DATASET_KEYS.map((key) => [key, empty.has(key) ? 0 : FIXTURES[key].length]),
  );
  counts.photos = FIXTURES.members.filter((m) => m.photo_path).length;
  return {
    boot_protocol: BOOT_PROTOCOL,
    manifest: { ...FIXTURE_MANIFEST, counts },
    viewer_context: FIXTURE_MANIFEST.viewer_context ?? null,
    favorite_hub_titles: { [FIXTURES.records[0].id]: FIXTURES.records[0].title },
    datasets,
    previews: FIXTURE_PREVIEWS,
    ...overrides,
  };
}

/** Deliver boot and every dataset, as if all the shard scripts had run. `overrides` shapes
 *  the boot payload — a different feature snapshot, no context at all, other starred hubs —
 *  and `empty` leaves named datasets out entirely, as an archive with none of them would. */
export function deliverFixtureArchive(
  overrides: Partial<BootPayload> = {},
  empty: readonly string[] = [],
): void {
  const skip = new Set(empty);
  ingest(["boot", 0, fixtureBoot(overrides, skip)]);
  for (const [key, rows] of Object.entries(FIXTURES)) {
    if (rows.length && !skip.has(key)) ingest([key, 0, { rows }]);
  }
}

/** A boot payload with hand-made dataset entries, for the loader's own cases. */
export function bootWith(datasets: DatasetIndexEntry[]): BootPayload {
  return { ...fixtureBoot(), datasets };
}

/** Fresh archive, fresh store — call between cases. */
export function resetArchive(): void {
  resetLoader();
  resetStore();
  delete (globalThis.window as { __DMD_DELIVER__?: unknown }).__DMD_DELIVER__;
  document.head.querySelectorAll("script[src^='viewer/data/']").forEach((s) => s.remove());
}

export type { DatasetKey };
