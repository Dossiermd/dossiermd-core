/**
 * The ROOT clinical fixture projected into the archive's own
 * measurement-row shape, and the report-scope policy a real export writes for it
 * (`tests/fixtures/measurement_policy_export_v1.json`, compared with a production export by
 * `tests/test_measurement_policy_export.py`). No handwritten condition matcher.
 */
import clinical from "../../../tests/fixtures/clinical_correctness.json";
import exported from "../../../tests/fixtures/measurement_policy_export_v1.json";
import type { DatasetRows } from "~/data/datasets";
import { MEASUREMENT_REGISTRY_V1 } from "@/lib/units";
import type { ArchiveResolvedPolicy, ResolvedMeasurementPolicySnapshot } from "~/data/contract";
import type { ArchiveMeasurementPolicy } from "~/data/measurement";

export const CLINICAL_MEMBER = exported.member_id;
export const CLINICAL_AS_OF = "2026-10-16T09:01:00Z";

/** A current (schema 6, registry 1) archive's measurement policy. */
export const READY_ARCHIVE: ArchiveMeasurementPolicy = { schema: 6, status: "ready", registry: MEASUREMENT_REGISTRY_V1 };

export function clinicalArchiveRows(memberId = CLINICAL_MEMBER): DatasetRows["measurements"][] {
  return clinical.readings.map((r, i) => ({
    id: `00000000-0000-0000-0000-${String(i + 1).padStart(12, "0")}`,
    member_id: memberId,
    metric_type: "blood_glucose",
    custom_metric: null,
    unit: r.unit,
    value: r.value,
    value2: null,
    measured_at: new Date(Date.parse(r.measured_at)).toISOString(),
    notes: null,
    source: "manual",
    canonical_value: r.expected_canonical_value,
    canonical_value2: null,
    canonical_unit: "mmol/L",
    canonical_status: "ready",
    canonical_version: 1,
  }) as unknown as DatasetRows["measurements"]);
}

const snapshots = (scope: "app" | "report") =>
  exported.ranges[scope] as unknown as ResolvedMeasurementPolicySnapshot[];

export function clinicalReportPolicy(): ArchiveResolvedPolicy {
  return snapshots("report")[0].policy;
}

export function clinicalAppPolicy(): ArchiveResolvedPolicy {
  return snapshots("app")[0].policy;
}

/** The same person with NO personal range: both scopes read "No reference", no suggestion archived. */
export function clinicalUnacceptedPolicy(scope: "app" | "report" = "report"): ArchiveResolvedPolicy {
  return (exported.unaccepted_ranges[scope] as unknown as ResolvedMeasurementPolicySnapshot[])[0].policy;
}

/** The exported metadata as boot carries it, re-keyed to `memberId`. */
export function clinicalPolicyMetadata(memberId = CLINICAL_MEMBER) {
  const rekey = (s: ResolvedMeasurementPolicySnapshot) => ({ ...s, member_id: memberId });
  return {
    measurement_policy_version: 1,
    resolved_measurement_ranges: { ...exported.ranges, app: snapshots("app").map(rekey), report: snapshots("report").map(rekey) },
  };
}
