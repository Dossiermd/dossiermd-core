import { AgpChart } from "@/components/AgpChart";
import { GLUCOSE_DISPLAY_UNIT } from "@/components/glucoseSummary";
import {
  SUMMARY_CONSENSUS_BANDS,
  SUMMARY_ESTIMATE,
  SUMMARY_SPARSE,
  SUMMARY_UNAVAILABLE,
  summaryForDisplay,
  summaryMethodLabel,
  type SummaryState,
} from "@/lib/measurementSummary";
import { drawableBand, formatBand } from "@/lib/schedule";
import type { SeriesSummary } from "@/lib/types";
import { cn } from "@/lib/utils";

// Half-hour slots: fine enough to show a meal excursion, coarse enough that each slot still
// holds several readings per day, so its percentiles mean something.
export const GLUCOSE_AGP_SLOTS = 48;

// Literal consensus band colours, ascending (very low → very high) as the server sends them.
const BAND_COLORS: Record<string, string> = {
  very_low: "bg-red-700",
  low: "bg-red-400",
  in_range: "bg-emerald-500",
  target: "bg-emerald-500",
  high: "bg-amber-400",
  very_high: "bg-orange-500",
};
const BAND_LABELS: Record<string, string> = {
  very_low: "Very low",
  low: "Low",
  in_range: "In range",
  target: "In range",
  high: "High",
  very_high: "Very high",
};

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-lg border p-3">
      <p className="text-xl font-bold leading-none">{value}</p>
      <p className="mt-1 text-xs text-muted-foreground">{label}</p>
      {hint && <p className="mt-0.5 text-[11px] text-muted-foreground/80">{hint}</p>}
    </div>
  );
}

/** A literal consensus table selected by its OWN unit (never converted from the other). */
function ConsensusBands({ s, unit }: { s: SeriesSummary; unit: string }) {
  const table = s.consensus_distributions?.[unit];
  if (!table || !table.percentages || table.bands.length !== table.percentages.length) return null;
  const rows = table.bands.map((b, i) => ({
    key: b.key ?? String(i),
    pct: table.percentages![i],
    count: b.count,
    range: b.lo == null ? `<${b.hi}` : b.hi == null ? `>${b.lo}` : `${b.lo}–${b.hi}`,
  })).reverse();
  return (
    <div>
      <div className="mb-1.5 flex items-center justify-between">
        <p className="text-sm font-medium">{SUMMARY_CONSENSUS_BANDS}</p>
        <p className="text-xs text-muted-foreground">{summaryMethodLabel(table.range_method)}</p>
      </div>
      <div className="flex h-4 w-full overflow-hidden rounded-full bg-muted">
        {rows.map((b) => (
          <div key={b.key} className={BAND_COLORS[b.key] ?? "bg-muted-foreground/40"} style={{ width: `${b.pct}%` }}
            title={`${BAND_LABELS[b.key] ?? b.key}: ${b.pct.toFixed(0)}%`} />
        ))}
      </div>
      <ul className="mt-3 space-y-1">
        {rows.map((b) => (
          <li key={b.key} className="flex items-center gap-2 text-sm">
            <span className={cn("size-2.5 shrink-0 rounded-full", BAND_COLORS[b.key] ?? "bg-muted-foreground/40")} />
            <span className="flex-1">
              {BAND_LABELS[b.key] ?? b.key} <span className="text-xs text-muted-foreground">({b.range} {table.unit})</span>
            </span>
            <span className="tabular-nums font-medium">{b.pct.toFixed(0)}%</span>
            <span className="w-12 text-right text-xs text-muted-foreground">{b.count}×</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Pure glucose presentation shared by the live card, Home, hubs and reports — from the
 * complete server summary only. Mean, GMI, CV, the primary-target share and the AGP profile are
 * the response's, in `displayUnit`; the primary target is the SERVER-RESOLVED policy (personal →
 * eligible condition → general) and never a fixed local band; literal consensus bands are a
 * separately labelled secondary table. `compact` keeps the headline figures and target share and
 * drops the AGP and consensus expansion (native/web Home).
 */
export function GlucoseAnalyticsBody({ summaryState, displayUnit = GLUCOSE_DISPLAY_UNIT, compact = false, loading = false }: {
  summaryState: SummaryState;
  displayUnit?: string;
  compact?: boolean;
  loading?: boolean;
}) {
  if (summaryState.status !== "ready") {
    return loading ? null : <p className="py-4 text-center text-sm text-muted-foreground">{summaryState.message}</p>;
  }
  const s = summaryForDisplay(summaryState.summary, displayUnit);
  if (!s) return <p>{SUMMARY_UNAVAILABLE}</p>;
  const excluded = s.excluded_unconvertible ?? 0;
  if (s.n === 0) {
    return excluded > 0
      ? <div><p>{SUMMARY_UNAVAILABLE}</p><p>{excluded} excluded from calculations — Unit needs review.</p></div>
      : <p className="py-4 text-center text-sm text-muted-foreground">No glucose readings in this range.</p>;
  }
  const unit = s.unit ?? displayUnit;
  const sparse = s.analytics_tier !== "full";
  const est = !sparse ? s.glucose_estimates : null;
  const band = drawableBand(s.resolved_range);
  const within = !sparse && s.percentages ? s.percentages.within : null;
  const fixed = (v: number | null | undefined, dp = 1) => (v == null ? "—" : v.toFixed(dp));
  return (
    <div className="space-y-4">
      {excluded > 0 && <p>{excluded} excluded from calculations — Unit needs review.</p>}
      <div className={cn("grid gap-3", compact ? "grid-cols-2" : "grid-cols-2 sm:grid-cols-4")}>
        <Stat label="Avg glucose" value={fixed(s.mean)} hint={unit} />
        {est?.gmi_percent != null && <Stat label="GMI" value={`${est.gmi_percent.toFixed(1)}%`} hint="est. A1c" />}
        {!compact && est?.cv_population_percent != null && (
          <Stat label="Variability" value={`${est.cv_population_percent.toFixed(0)}%`} hint="CV · aim <36%" />
        )}
        <Stat label="Readings" value={`${s.n.toLocaleString()}`} hint="in this window" />
      </div>
      {sparse && <p className="text-xs text-muted-foreground">{SUMMARY_SPARSE}</p>}
      {within != null && band.low != null && band.high != null && (
        <div>
          <div className="mb-1.5 flex items-center justify-between">
            <p className="text-sm font-medium">
              {s.resolved_range?.label ?? "Target"} {formatBand(band.low, band.high)} {unit}
            </p>
            <p className="text-sm text-muted-foreground">
              <span className="font-medium text-foreground">{within.toFixed(0)}%</span> in target
            </p>
          </div>
          <p className="text-xs text-muted-foreground">{summaryMethodLabel(s.range_method)}</p>
        </div>
      )}
      {!compact && (
        <AgpChart profile={s.profile ?? []} unit={unit} low={band.low ?? null} high={band.high ?? null} />
      )}
      {!compact && !sparse && <ConsensusBands s={s} unit={unit} />}
      <p className="text-xs text-muted-foreground">
        Lowest {fixed(s.min)} · Highest {fixed(s.max)} {unit}. {est ? `${SUMMARY_ESTIMATE}. ` : ""}Not medical advice.
      </p>
    </div>
  );
}
