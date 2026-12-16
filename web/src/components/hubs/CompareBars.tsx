import { useFormatPreferences } from "@/lib/formatPreferences";
import { resolvedWindowDates } from "@/lib/hubChart";
import { STAT_LABELS, type StatKind } from "@/lib/hubEditor";
import { HubCopy, omittedSeriesLine } from "@/lib/hubs";
import type { CompareData, SeriesRef } from "@/lib/hubTypes";
import { formatLabValue } from "@/lib/labs";
import { formatDate } from "@/lib/utils";

type Row = CompareData["rows"][number];

function num(v: number): string {
  return (Math.round(v * 10) / 10).toLocaleString(undefined, { maximumFractionDigits: 1 });
}

function withUnit(v: number | null | undefined, unit: string | null | undefined, stat: string, seriesRef?: SeriesRef, numberLocale?: string): string {
  if (v == null) return "—";
  if (stat === "in_range_pct") return `${num(v)}%`;
  if (stat === "count") return num(v);
  const value = seriesRef?.domain === "lab" ? formatLabValue(seriesRef.key, v, unit, numberLocale) : num(v);
  return unit ? `${value} ${unit}` : value;
}

function readings(n: number): string {
  return `${n} ${n === 1 ? "reading" : "readings"}`;
}

function windowLabel(w: CompareData["window_a"], timeZone: string): string {
  const dates = resolvedWindowDates(w, timeZone);
  return `${formatDate(dates.start)} – ${formatDate(dates.end)}`;
}

function RowChart({ row, stat, numberLocale }: { row: Row; stat: string; numberLocale?: string }) {
  const valueText = (v: number | null | undefined) => withUnit(v, row.unit, stat, row.ref, numberLocale);
  const statLabel = STAT_LABELS[stat as StatKind] ?? stat;
  const unit = stat === "in_range_pct" ? "%" : stat === "count" ? null : row.unit;
  const axisTitle = unit ? `${statLabel} (${unit})` : statLabel;
  const lo = Math.min(0, row.a ?? 0, row.b ?? 0);
  const hi = Math.max(0, row.a ?? 0, row.b ?? 0);
  const x = (v: number) => 62 + ((v - lo) / (hi - lo || 1)) * 200;
  const zero = x(0);
  const bar = (v: number | null | undefined) => Math.abs(x(v ?? 0) - zero);
  const name = `${row.label}: ${HubCopy.before.toLowerCase()} ${valueText(row.a)} (${readings(row.a_n)}), ${HubCopy.after.toLowerCase()} ${valueText(row.b)} (${readings(row.b_n)})`;
  return (
    <div>
      <p className="text-sm font-medium">{row.label}</p>
      <svg viewBox="0 0 340 92" className="w-full text-[10px]" role="img" aria-label={name}>
        <text transform="translate(8 34) rotate(-90)" textAnchor="middle" className="fill-muted-foreground">
          Period
        </text>
        {(
          [
            [HubCopy.before, row.a, row.a_n, 14],
            [HubCopy.after, row.b, row.b_n, 40],
          ] as const
        ).map(([label, v, n, y]) => (
          <g key={label}>
            <text x={56} y={y + 9} textAnchor="end" className="fill-muted-foreground">
              {label}
            </text>
            <rect x={Math.min(zero, x(v ?? 0))} y={y} width={bar(v)} height={16} rx={3} className={label === HubCopy.before ? "fill-muted-foreground/40" : "fill-primary"} />
            <text x={Math.max(zero, x(v ?? 0)) + 4} y={y + 11} className="fill-foreground">
              {valueText(v)} · n = {n}
            </text>
          </g>
        ))}
        <line data-zero x1={zero} x2={zero} y1={10} y2={60} className="stroke-border" />
        <line x1={62} x2={330} y1={62} y2={62} className="stroke-border" />
        <text x={196} y={84} textAnchor="middle" className="fill-muted-foreground">
          {axisTitle}
        </text>
      </svg>
      <p className="text-xs text-muted-foreground">
        {row.withheld || row.delta == null
          ? "Too few readings in one period to compare."
          : `Change: ${row.delta > 0 ? "+" : row.delta < 0 ? "−" : "±"}${valueText(Math.abs(row.delta))}`}
      </p>
    </div>
  );
}

/**
 * Compare two periods: the same statistic in each window, per series, each bar
 * labelled with its n. The change is withheld (server) below SPARSE_READINGS on either side,
 * and the tile says so. PURE.
 */
export function CompareBars({ data, description, timeZone = "UTC", numberLocale }: { data: CompareData; description: string; timeZone?: string; numberLocale?: string }) {
  useFormatPreferences();
  return (
    <div role="group" aria-label={description} className="space-y-4">
      <p className="text-xs text-muted-foreground">
        {HubCopy.before}: {windowLabel(data.window_a, timeZone)} · {HubCopy.after}: {windowLabel(data.window_b, timeZone)}
      </p>
      {data.rows.map((row, i) => (
        <RowChart key={`${row.label}-${i}`} row={row} stat={data.stat} numberLocale={numberLocale} />
      ))}
      {(data.omitted ?? []).map((o) => (
        <p key={o.label} className="text-xs text-muted-foreground">
          {omittedSeriesLine(o)}
        </p>
      ))}
    </div>
  );
}
