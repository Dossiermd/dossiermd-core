import { expect, it } from "vitest";
import type { Measurement } from "@/lib/types";
import inputs from "../../../tests/fixtures/measurement_summary_reducer_inputs_v1.json";
import shared from "../../../tests/fixtures/day_total_sources_v1.json";
import { FIXTURES, MAYA } from "~/test/fixtures";
import { READY_ARCHIVE } from "~/test/clinical";
import type { ArchiveResolvedPolicy } from "./contract";
import type { DatasetRows } from "./datasets";
import { legacyMeasurementBuckets } from "./measurement";
import { reduceMeasurementSummary, seriesKeyOf } from "./measurementSummary";
import { buildReport } from "./report";
import { edgeBuckets } from "./series";

// The archive's own totals follow the live app's rule (ADR-0075): one automatic source per day.
const rowsOf = (readings: (typeof shared.cases)[number]["readings"]) => readings.map((r) => ({
  ...FIXTURES.measurements[0], id: r.id, member_id: MAYA, metric_type: "steps" as const, custom_metric: null,
  measured_at: r.at, value: r.value, value2: null, unit: "steps", canonical_value: r.value, canonical_value2: null,
  canonical_unit: "steps", canonical_status: "ready", canonical_version: 1, source: r.source, source_app: r.source_app,
}) as unknown as Measurement & DatasetRows["measurements"]);

it.each(shared.cases)("$id", ({ readings, counted, totals }) => {
  const rows = rowsOf(readings);
  const buckets = legacyMeasurementBuckets(rows);
  expect(Object.fromEntries(buckets.map((b) => [b.day, b.total]))).toEqual(totals);
  expect(buckets.reduce((n, b) => n + b.count, 0)).toBe(rows.length);

  for (const [day, total] of Object.entries(totals)) {
    const startMs = Date.parse(`${day}T00:00:00Z`);
    const [edge] = edgeBuckets({
      id: { key: "steps", metric: "steps", customMetric: null }, readings: rows,
      edges: [{ day, hour: 0, startMs, endMs: startMs + 86_400_000 }], unit: "steps",
    });
    expect(edge.total).toBe(total);
  }

  const summary = reduceMeasurementSummary(rows, {
    scope: { key: seriesKeyOf(rows[0]), window: { startMs: null, endExclusiveMs: null, tz: "UTC" } },
    policy: inputs.cases.cumulative_steps.policy as unknown as ArchiveResolvedPolicy,
    generatedAt: "2026-10-20T00:00:00Z", complete: true, archive: READY_ARCHIVE,
  });
  expect(summary.daily_totals?.total).toBe(Object.values(totals).reduce((n, t) => n + t, 0));

  const report = buildReport({ members: FIXTURES.members, measurements: rows }, { memberIds: [MAYA], sections: ["measurements"] });
  expect(report.measurements.map((m) => m.value).sort()).toEqual(
    rows.filter((r) => counted.includes(r.id)).map((r) => r.value).sort());
});
