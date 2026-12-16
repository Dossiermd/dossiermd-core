import { useMemo } from "react";
import { MeasurementChart } from "@/components/MeasurementChart";
import type { DoseLog, Measurement } from "@/lib/types";

/** Insulin doses (any source) as one chart series, oldest first. */
export function insulinSeries(doses: DoseLog[]): Measurement[] {
  return doses
    .filter((d) => d.kind === "insulin" && d.amount != null)
    .map((d) => ({
      id: d.id,
      member_id: d.member_id,
      metric_type: "other" as const,
      custom_metric: "Insulin",
      unit: d.unit ?? "units",
      measured_at: d.taken_at,
      value: d.amount as number,
      value2: null,
      notes: d.notes,
      source: d.source,
      source_id: null,
      source_label: null,
    }))
    .sort((a, b) => new Date(a.measured_at).getTime() - new Date(b.measured_at).getTime());
}

/** The insulin-over-time chart — DosesCard's, the hub insulin tile's (in-app and shared).
 *  PURE. Nothing below two doses: one point is not a trend. */
export function InsulinChart({ doses, showControls = false }: { doses: DoseLog[]; showControls?: boolean }) {
  const data = useMemo(() => insulinSeries(doses), [doses]);
  if (data.length < 2) return null;
  return (
    <figure className="w-full">
      <figcaption className="mb-1 text-center text-sm text-muted-foreground">Insulin over time</figcaption>
      <MeasurementChart spokenTrend showControls={showControls} data={data} refLow={null} refHigh={null} yLabel={`Insulin (${data[0].unit ?? "units"})`} />
    </figure>
  );
}
