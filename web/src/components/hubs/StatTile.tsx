import { useFormatPreferences } from "@/lib/formatPreferences";
import { STAT_LABELS, type StatKind } from "@/lib/hubEditor";
import type { SeriesRef, StatData } from "@/lib/hubTypes";
import { formatLabValue } from "@/lib/labs";
import { rangeVerdictLabel } from "@/lib/ranges";
import { cn, formatDateTime } from "@/lib/utils";

const IN_RANGE: Record<string, { label: string; cls: string }> = {
  low: { label: "Below range", cls: "bg-ochre-tint text-ochre" },
  normal: { label: "In range", cls: "bg-accent text-primary" },
  high: { label: "Above range", cls: "bg-clay-tint text-clay" },
};

/**
 * The verdict chip. A measurement series is judged against the person's OWN range, so it uses the
 * shared range wording (`rangeVerdictLabel`: "Within/Above/Below your range" — twin of Android
 * `Hubs.kt` / iOS `HubState.swift inRangeLabel`); a lab series keeps the lab's reference wording.
 */
function verdictChip(inRange: string, seriesRef?: SeriesRef): { label: string; cls: string } | null {
  const chip = IN_RANGE[inRange];
  if (!chip) return null;
  if (seriesRef?.domain === "lab") return chip;
  return { ...chip, label: rangeVerdictLabel(inRange as "low" | "normal" | "high") };
}

function num(v: number): string {
  return (Math.round(v * 10) / 10).toLocaleString(undefined, { maximumFractionDigits: 1 });
}

function signed(v: number, format = num): string {
  if (v === 0) return `±${format(0)}`;
  return `${v > 0 ? "+" : "−"}${format(Math.abs(v))}`;
}

// ↔ Android/iOS HubState: only concentration statistics use the lab display policy.
function statNumber(v: number, stat: string, unit?: string | null, seriesRef?: SeriesRef, numberLocale?: string): string {
  return seriesRef?.domain === "lab" && stat !== "count" && stat !== "in_range_pct"
    ? formatLabValue(seriesRef.key, v, unit, numberLocale) : num(v);
}

/** "82 kg", "120/80 mmHg", "64%", "12" — the value exactly as the tile states it. */
export function statValueText(d: Pick<StatData, "stat" | "value" | "value2" | "unit">, seriesRef?: SeriesRef, numberLocale?: string): string {
  if (d.value == null) return "—";
  const format = (v: number) => statNumber(v, d.stat, d.unit, seriesRef, numberLocale);
  const v = d.value2 != null ? `${format(d.value)}/${format(d.value2)}` : format(d.value);
  if (d.stat === "in_range_pct") return `${v}%`;
  if (d.stat === "count" || !d.unit) return v;
  return `${v} ${d.unit}`;
}

function readings(n: number): string {
  return `${n.toLocaleString()} ${n === 1 ? "reading" : "readings"}`;
}

/**
 * A number tile: the value, how many readings it rests on, its in-range verdict,
 * and the change vs the previous period — the delta is WITHHELD by the server below
 * SPARSE_READINGS on either side, and this says so rather than printing a guess.
 */
export function StatTile({ data, seriesRef, description, numberLocale }: { data: StatData; seriesRef?: SeriesRef; description?: string; numberLocale?: string }) {
  useFormatPreferences();
  const stat = data.stat as StatKind;
  const band = data.in_range ? verdictChip(data.in_range, seriesRef) : null;
  const unitSuffix = stat === "in_range_pct" ? " points" : stat === "count" || !data.unit ? "" : ` ${data.unit}`;
  const meta = [
    STAT_LABELS[stat],
    stat === "latest" && data.latest_at ? formatDateTime(data.latest_at) : null,
    stat !== "latest" && stat !== "count" ? `from ${readings(data.n)}` : null,
  ].filter(Boolean);
  return (
    <div role="group" aria-label={description} className="space-y-2">
      <p className="text-3xl font-bold leading-none tabular-nums">{statValueText(data, seriesRef, numberLocale)}</p>
      <p className="text-xs text-muted-foreground">{meta.join(" · ")}</p>
      {band && (
        <span className={cn("inline-block rounded-full px-2 py-0.5 text-[11px] font-semibold", band.cls)}>
          {band.label}
        </span>
      )}
      {data.previous_n != null && (
        <div className="text-sm">
          {data.delta != null ? (
            <p>
              Change vs previous period:{" "}
              <span className="font-medium tabular-nums">
                {signed(data.delta, (v) => statNumber(v, data.stat, data.unit, seriesRef, numberLocale))}
                {unitSuffix}
              </span>
            </p>
          ) : (
            <p>Too few readings to compare with the previous period.</p>
          )}
          <p className="text-xs text-muted-foreground">
            Previous period:{" "}
            {statValueText({
              stat: data.stat,
              value: data.previous ?? null,
              value2: data.previous_value2 ?? null,
              unit: data.unit ?? null,
            }, seriesRef, numberLocale)}{" "}
            from {readings(data.previous_n)}
          </p>
        </div>
      )}
    </div>
  );
}
