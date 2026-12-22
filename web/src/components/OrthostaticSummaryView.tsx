import { MeasurementChart } from "@/components/MeasurementChart";
import { useFormatPreferences } from "@/lib/formatPreferences";
import type { OrthostaticSummary } from "@/lib/triggers";
import type { Measurement } from "@/lib/types";
import { civilNoonIso } from "@/lib/utils";

function Tile({ label, value, unit }: { label: string; value: string; unit?: string }) {
  return (
    <div className="rounded-xl border border-border bg-muted/40 p-3 text-center">
      <p className="text-lg font-semibold">
        {value}
        {unit && <span className="ml-0.5 text-xs font-normal text-muted-foreground">{unit}</span>}
      </p>
      <p className="text-xs text-muted-foreground">{label}</p>
    </div>
  );
}

/** The active-stand evidence pack (count, average/latest rise, % meeting the threshold) and
 *  its trend. PURE — StandTestPanel fetches; the shared/archived paths pass `orthostatic`. */
export function OrthostaticSummaryView({
  summary: s,
  memberId,
  showControls = false,
  emptyText = "No stand tests yet. Log one to start building your orthostatic trend.",
}: {
  summary: OrthostaticSummary | null | undefined;
  memberId: string;
  showControls?: boolean;
  emptyText?: string;
}) {
  useFormatPreferences();
  if (!s || s.count === 0) {
    return <p className="rounded-xl border border-border bg-muted/40 p-3 text-sm text-muted-foreground">{emptyText}</p>;
  }
  const trend: Measurement[] = (s.trend ?? []).map((t) => ({
    id: t.date,
    member_id: memberId,
    metric_type: "other" as const,
    custom_metric: "Orthostatic ΔHR",
    unit: "bpm",
    measured_at: civilNoonIso(t.date),
    value: t.peak_delta,
    value2: null,
    notes: null,
    source: "manual" as const,
    source_id: null,
    source_label: null,
  }));
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Tile label="Tests" value={String(s.count)} />
        <Tile label="Avg rise" value={`+${s.avg_peak_delta ?? 0}`} unit="bpm" />
        <Tile label="Latest" value={`+${s.latest_peak_delta ?? 0}`} unit="bpm" />
        <Tile label={`≥${s.threshold} bpm`} value={`${s.pct_meeting_threshold ?? 0}%`} />
      </div>
      {trend.length >= 2 && (
        <figure className="w-full">
          <figcaption className="mb-1 text-center text-sm text-muted-foreground">Standing HR rise (Δbpm) per test</figcaption>
          <MeasurementChart spokenTrend showControls={showControls} data={trend} refLow={null} refHigh={s.threshold} yLabel="Δ HR (bpm)" />
        </figure>
      )}
    </div>
  );
}
