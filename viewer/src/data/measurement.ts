/** Archive policy selection. Conversion stays in web's shared registry evaluator. */
import type { Measurement } from "@/lib/types";
import { countedInDayTotal } from "@/lib/dayTotals";
import { isCumulativeMetric, promotedMetricFor } from "@/lib/schedule";
import {
  MEASUREMENT_REGISTRY_V1, measurementForComputation, measurementForDisplay,
  metricDefinition, metricValueOrNull, type UnitDefinition,
} from "@/lib/units";
import type { BootPayload } from "./contract";
import type { MeasurementDailyBucket } from "./datasets";
import { bootOrNull } from "./loader";

export interface ArchiveMeasurementPolicy {
  schema: number;
  status: "ready" | "recomputed" | "unsupported";
  registry: Record<string, UnitDefinition>;
}

const object = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

export function archiveMeasurementPolicy(boot: BootPayload | null = bootOrNull()): ArchiveMeasurementPolicy {
  const schema = boot?.manifest.schema_version ?? 3;
  const snapshot = boot?.manifest.measurement_units ?? boot?.measurement_units;
  // Schemas 4 and 5 were also written WITHOUT canonical measurements (dataset omissions, hub
  // privacy ancestry); 6 carries them with the registry snapshot. A snapshot-less archive below 6
  // therefore reads with the schema-3 (recomputed) measurement layout.
  if (!snapshot && schema <= 5) return { schema: 3, status: "recomputed", registry: MEASUREMENT_REGISTRY_V1 };
  const metrics = snapshot?.metrics;
  const valid = snapshot?.registry_version === 1 && object(metrics) && Object.keys(metrics).length > 0 &&
    Object.values(metrics).every((raw) => {
      if (!object(raw)) return false;
      const d = raw as unknown as UnitDefinition;
      return typeof d.canonical_unit === "string" && typeof d.dimension === "string" && Array.isArray(d.allowed_units) &&
        d.allowed_units.every(u => typeof u === "string") &&
        object(d.aliases) && object(d.scale_offset) && d.allowed_units.includes(d.canonical_unit) &&
        Object.values(d.aliases).every(u => typeof u === "string" && d.allowed_units.includes(u)) &&
        d.allowed_units.every(u => {
          const c = d.scale_offset[u];
          return Object.prototype.hasOwnProperty.call(d.scale_offset,u) && object(c) && Number.isFinite(c.scale) && c.scale > 0 && Number.isFinite(c.offset);
        }) && (d.bounds === null || (object(d.bounds) &&
          [d.bounds.hard_min,d.bounds.hard_max,d.bounds.soft_min,d.bounds.soft_max].every(Number.isFinite) &&
          [d.bounds.value2_hard_min,d.bounds.value2_hard_max].every(v => v === null || Number.isFinite(v)) &&
          d.bounds.hard_min <= d.bounds.hard_max));
    });
  return { schema, status: valid && schema <= 6 ? "ready" : "unsupported", registry: valid ? metrics as Record<string, UnitDefinition> : {} };
}

/** Originals never change. Schema ≤3 alone may reconstruct a lane from stored unit. */
export function archiveMeasurement(m: Measurement, policy = archiveMeasurementPolicy()): Measurement | null {
  if (policy.status === "unsupported") return null;
  if (policy.schema >= 4) return measurementForComputation(m, policy.registry);
  const promoted = m.metric_type === "other" ? promotedMetricFor(m.custom_metric) : null;
  if (promoted) m = { ...m, metric_type: promoted, custom_metric: null };
  const d = metricDefinition(m.metric_type, policy.registry);
  const unit = d?.canonical_unit ?? (m.unit ?? "").trim();
  const value = metricValueOrNull(m.metric_type, m.value, m.unit, unit, "value", undefined, policy.registry);
  const value2 = m.value2 == null ? null : metricValueOrNull(m.metric_type, m.value2, m.unit, unit, "value", undefined, policy.registry);
  if (value === null || (m.value2 != null && value2 === null)) return null;
  if (d?.bounds && (value < d.bounds.hard_min || value > d.bounds.hard_max ||
    (value2 != null && ((d.bounds.value2_hard_min != null && value2 < d.bounds.value2_hard_min) ||
      (d.bounds.value2_hard_max != null && value2 > d.bounds.value2_hard_max))))) return null;
  return measurementForComputation({ ...m, canonical_value: d ? value : null,
    canonical_value2: d ? value2 : null, canonical_unit: d ? unit : null,
    canonical_status: d ? "ready" : "custom", canonical_version: 1 }, policy.registry);
}

export function archiveMeasurementDisplay(m: Measurement, unit: string, policy = archiveMeasurementPolicy()): Measurement | null {
  const checked = archiveMeasurement(m, policy);
  return checked ? measurementForDisplay(checked, unit, policy.registry) : null;
}

/** Legacy caches contain entered sums; rebuild only from a fully delivered raw dataset. */
export function legacyMeasurementBuckets(rows: Measurement[], policy = archiveMeasurementPolicy()): MeasurementDailyBucket[] {
  const grouped = new Map<string, { original: Measurement[]; checked: Measurement[] }>();
  for (const original of [...rows].sort((a,b) => a.measured_at.localeCompare(b.measured_at))) {
    const promoted = original.metric_type === "other" ? promotedMetricFor(original.custom_metric) : null;
    const m = promoted ? { ...original, metric_type: promoted, custom_metric: null } : original;
    const checked = archiveMeasurement(m, policy);
    const unit = metricDefinition(m.metric_type, policy.registry)?.canonical_unit ?? (m.unit ?? "").trim();
    const key = JSON.stringify([m.member_id, m.metric_type, m.custom_metric ?? null, unit, m.measured_at.slice(0,10)]);
    const group = grouped.get(key) ?? { original: [], checked: [] };
    group.original.push(m);
    if (checked) group.checked.push(checked);
    grouped.set(key, group);
  }
  return [...grouped.values()].map(({ original, checked }) => {
    const first = original[0];
    const values = checked.map(m => m.value);
    const counted = isCumulativeMetric(first.metric_type, first.custom_metric)
      ? countedInDayTotal(checked, () => "").map(m => m.value) : values;
    return { member_id: first.member_id, metric_type: first.metric_type, custom_metric: first.custom_metric,
      unit: metricDefinition(first.metric_type, policy.registry)?.canonical_unit ?? (first.unit ?? "").trim(),
      day: first.measured_at.slice(0,10), count: checked.length, n_total: original.length,
      excluded_unconvertible: original.length - checked.length,
      total: counted.length ? counted.reduce((a,b) => a+b,0) : null,
      min: values.length ? values.reduce((a,b) => Math.min(a,b)) : null,
      max: values.length ? values.reduce((a,b) => Math.max(a,b)) : null,
      first: checked[0]?.value ?? null,
      last: checked[checked.length-1]?.value ?? null,
      unavailable_reason: values.length ? null : "no_convertible_values" };
  });
}
