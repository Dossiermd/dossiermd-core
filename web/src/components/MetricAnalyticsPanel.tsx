import { Minus, TrendingDown, TrendingUp } from "lucide-react";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { BmiChildNote } from "@/components/BodyComposition";
import { Disclosure } from "@/components/ui/disclosure";
import { SectionLabel } from "@/components/ui/section";
import {
  type Bucket,
  bmiCategory,
  bpCategory,
  bpRangeCaption,
  fencesFromQuartiles,
  histogramFromSummary,
  partOfDayFromSummary,
  weekdayFromSummary,
} from "@/lib/analytics";
import {
  latestReadingLabel,
  summaryForDisplay,
  summaryMethodLabel,
  SUMMARY_SPARSE,
  SUMMARY_UNAVAILABLE,
  type SummaryState,
} from "@/lib/measurementSummary";
import {
  ordinal,
  percentileDefsFor,
  percentileFor,
  type PctSex,
} from "@/lib/percentiles";
import { RangeCopy } from "@/lib/ranges";
import { drawableBand, formatBand, formatReadingValue, metricGoodDirection, trendTone } from "@/lib/schedule";
import type { MetricType, SeriesSummary } from "@/lib/types";
import { isIntervalScale } from "@/lib/units";
import { cn, formatDateTime } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";

function num(n: number | null | undefined, dp = 1): string {
  if (n == null) return "—";
  return Number.isInteger(n) ? String(n) : n.toFixed(dp);
}

function Stat({
  label,
  value,
  tone,
  help,
}: {
  label: string;
  value: string;
  tone?: string;
  // Plain-language explanation of a jargon stat, surfaced on hover/focus (progressive
  // disclosure — a newcomer isn't expected to know "IQR").
  help?: string;
}) {
  return (
    // `min-w-0` + wrapping keep a long value inside its own grid cell.
    <div
      className={cn(
        "min-w-0 py-1",
        help && "rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
      )}
      title={help}
      role={help ? "group" : undefined}
      tabIndex={help ? 0 : undefined}
      aria-label={help ? `${label}: ${value}. ${help}` : undefined}
    >
      <p
        className={cn(
          "font-serif text-2xl font-medium tabular-nums leading-none [overflow-wrap:anywhere]",
          tone,
        )}
      >
        {value}
      </p>
      <p className={cn("mt-1.5 text-xs text-muted-foreground", help && "underline decoration-dotted underline-offset-2")}>
        {label}
      </p>
    </div>
  );
}

/** Tint classes for a semantic trend tone (up isn't always "bad" — steps/HRV improve upward). */
function toneClasses(tone: "good" | "bad" | "neutral"): string {
  return tone === "good"
    ? "bg-sage-tint text-sage"
    : tone === "bad"
      ? "bg-ochre-tint text-ochre"
      : "bg-steel-tint text-steel";
}

/** Window-trend pill from the SERVER summary's `trend`, coloured by the metric's good direction. */
function TrendPill({
  dir,
  tone,
  value,
}: {
  dir: "up" | "down" | "steady";
  tone: "good" | "bad" | "neutral";
  value: string;
}) {
  const Icon = dir === "up" ? TrendingUp : dir === "down" ? TrendingDown : Minus;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-semibold",
        toneClasses(tone),
      )}
    >
      <Icon className="size-3.5" />
      {dir === "steady" ? "Steady" : value}
    </span>
  );
}

const pct = (v: number | null | undefined) => (v == null ? null : Math.round(v));

/** The summary's coded urgent latest reading, or nothing. `s` is already in the shown unit. */
export function UrgentReading({ s, unit }: { s: SeriesSummary; unit: string }) {
  if (!s.urgency) return null;
  return (
    <p role="status" className="text-sm font-medium text-ochre">
      {latestReadingLabel(formatDateTime(s.urgency.observed_at))}:{" "}
      {num(s.urgency.value)}{s.urgency.value2 != null ? `/${num(s.urgency.value2)}` : ""}{unit ? ` ${unit}` : ""}
    </p>
  );
}

/**
 * Below-the-chart analytics for a metric — rendered ONLY from the complete server
 * summary for the exact window on screen. Every figure, share, distribution, pattern and
 * trend is the response's; nothing is reduced from the chart's (possibly decimated or bucketed)
 * drawing points, and a missing, mismatched or unsupported summary shows the unavailable copy
 * instead of a local fallback. Bands and shares use the response's server-resolved policy.
 *
 * The response's `analytics_tier` gates the panel: hidden at n = 0/1 (the latest/urgent fact
 * still shows), sparse at n = 2–4 (descriptive facts only, with the sparse copy), full from 5.
 */
export function MetricAnalyticsPanel({
  summaryState,
  displayUnit,
  metric,
  unit,
  cumulative,
  windowLabel,
  sex,
  ageYears,
  adultBmiBands = true,
  growthHref = null,
  forPrint = false,
  sparseHint = true,
}: {
  /** The scope-validated CANONICAL summary (`summaryForScope`). */
  summaryState: SummaryState;
  /** The unit the account reads this metric in; null keeps the response's unit. */
  displayUnit: string | null;
  metric: MetricType;
  unit: string;
  cumulative: boolean;
  /** How the counted window should be described, e.g. "last 14 days". */
  windowLabel?: string;
  // Optional — the population-percentile block. Only for metrics with a reference table AND a
  // known age + sex.
  sex?: PctSex | null;
  ageYears?: number | null;
  // False for someone known to be under 18 (`isKnownMinor`, or a report's own word). `ageYears` can't
  // say: a birth date may be stale, or hold only the year, from which a 17-year-old can read as 18.
  adultBmiBands?: boolean;
  // The person's Growth page, when reachable: a known child's BMI links there instead of
  // showing an adult category.
  growthHref?: string | null;
  // In a report/print context the collapsed disclosures are pinned open.
  forPrint?: boolean;
  // The clinician report turns off the "log more readings" hint.
  sparseHint?: boolean;
}) {
  useFormatPreferences();
  if (summaryState.status !== "ready") {
    return <div role="status"><p>{summaryState.message}</p></div>;
  }
  const s = displayUnit ? summaryForDisplay(summaryState.summary, displayUnit) : summaryState.summary;
  if (!s) return <div role="status"><p>{SUMMARY_UNAVAILABLE}</p></div>;
  const excluded = s.excluded_unconvertible ?? 0;
  const u = unit ? ` ${unit}` : "";
  if (s.n === 0 || s.unavailable_reason) {
    return excluded > 0 || s.unavailable_reason ? (
      <div role="status">
        <p>{SUMMARY_UNAVAILABLE}</p>
        {excluded > 0 && <p>{excluded} excluded from calculations — Unit needs review.</p>}
      </div>
    ) : null;
  }
  // A coded urgent latest fact is shown whatever the tier.
  const urgent = <UrgentReading s={s} unit={unit} />;
  if (s.analytics_tier === "hidden") return urgent;
  const sparse = s.analytics_tier === "sparse";
  const band = drawableBand(s.resolved_range);
  const low = band.low ?? null;
  const high = band.high ?? null;
  const bp = metric === "blood_pressure";
  const v2 = s.value2 ?? null;
  const sysOnly = bp ? " (systolic)" : "";
  const latest = s.latest;
  const daily = s.daily_totals;

  const extremeNote = (() => {
    if (bp || cumulative || sparse) return null;
    const { p25, p75, median } = s;
    if (p25 == null || p75 == null || median == null) return null;
    const fences = fencesFromQuartiles(p25, p75, median);
    if (!fences || s.max == null || s.min == null || s.mean == null || !(s.max > fences.high || s.min < fences.low)) return null;
    return `Extreme readings pull this average ${s.mean < median ? "down" : "up"}. The median, ${num(median)}${u}, is a steadier guide.`;
  })();

  // The server's per-window trend (full tier only); absent → no pill at all.
  const trend = !sparse && s.trend ? s.trend : null;
  const dir: "up" | "down" | "steady" = !trend || Math.abs(trend.delta) < 1e-9 ? "steady" : trend.delta > 0 ? "up" : "down";
  const tone = trendTone(metricGoodDirection(metric, s.custom_metric ?? undefined), dir);
  const trendPill = trend && (
    <div className="flex items-center gap-2 text-sm text-muted-foreground">
      {bp ? "Recent trend (systolic)" : "Recent trend"}
      <TrendPill dir={dir} tone={tone} value={`${num(Math.abs(trend.delta))}${u}`} />
    </div>
  );

  const shares = !sparse && s.percentages
    ? { below: pct(s.percentages.below)!, within: pct(s.percentages.within)!, above: pct(s.percentages.above)! }
    : null;
  const rangeBar = shares && (
    <RangeBar
      dist={shares}
      title={summaryMethodLabel(s.range_method) ?? "Share of readings"}
      low={bp ? null : low}
      high={bp ? null : high}
      unit={unit}
      caption={bp ? bpRangeCaption(low, high, band.value2Low, band.value2High, unit) ?? undefined : undefined}
    />
  );

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between pb-2">
        <SectionLabel>Analytics</SectionLabel>
        <span className="text-xs text-muted-foreground">
          {cumulative
            ? `${daily?.days_logged ?? 0} day${daily?.days_logged === 1 ? "" : "s"}`
            : `${s.n} reading${s.n === 1 ? "" : "s"}`}
        </span>
      </CardHeader>
      <CardContent className="space-y-4">
        {urgent}
        {excluded > 0 && <p>{excluded} excluded from calculations — Unit needs review.</p>}

        <Insights metric={metric} s={s} unit={unit} low={low} high={high} sparse={sparse}
          adultBmiBands={adultBmiBands} growthHref={growthHref} />

        {bp ? (
          <>
            {/* The average leads the insights above ("Average BP"), so it isn't repeated here. */}
            <div className="grid grid-cols-2 gap-3">
              <Stat
                label="Latest"
                value={latest ? `${num(latest.value)}/${latest.value2 != null ? num(latest.value2) : "—"}${u}` : "—"}
              />
              <Stat
                label="Range"
                value={`${num(s.min)}/${num(v2?.min)}–${num(s.max)}/${num(v2?.max)}${u}`}
                help="Lowest and highest systolic, and lowest and highest diastolic — not necessarily from the same reading."
              />
            </div>
            {trendPill}
          </>
        ) : cumulative && daily ? (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat label="Daily average" value={`${num(daily.mean, 0)}${u}`} help="Per logged day." />
            <Stat label="Best day" value={`${num(daily.max, 0)}${u}`} />
            <Stat label="Total" value={`${num(daily.total, 0)}${u}`} />
            <Stat label="Days logged" value={daily.days_logged != null ? String(daily.days_logged) : "—"} />
          </div>
        ) : (
          <>
            <div className="grid grid-cols-3 gap-3">
              <Stat label="Latest" value={latest ? `${num(latest.value)}${u}` : "—"} />
              <Stat
                label="Average"
                value={`${num(s.mean)}${u}`}
                help={extremeNote ? "A plain average — an extreme reading can move it a long way." : undefined}
              />
              <Stat label="Range" value={`${num(s.min)}–${num(s.max)}${u}`} />
            </div>
            {extremeNote && <p className="text-xs text-muted-foreground">{extremeNote}</p>}
            {trendPill}
          </>
        )}

        {rangeBar}

        {sparse && sparseHint && <p className="text-xs text-muted-foreground">{SUMMARY_SPARSE}</p>}

        {!cumulative && !sparse && (
          <Disclosure label="More statistics" forceOpen={forPrint}>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              <Stat label={`Median${sysOnly}`} value={`${num(s.median)}${u}`} help="The middle reading." />
              <Stat
                label={`Middle 50%${sysOnly}`}
                value={`${num(s.p25)}–${num(s.p75)}${u}`}
                help="Where the central half of readings fall (25th–75th percentile / IQR)."
              />
              <Stat
                label={`Spread (SD)${sysOnly}`}
                value={`±${num(s.sd)}${u}`}
                help="Standard deviation — typical distance of a reading from the average."
              />
              {s.sd != null && s.mean != null && s.mean !== 0 && !isIntervalScale(metric, s.unit) && (
                <Stat
                  label={`Consistency (CV)${sysOnly}`}
                  value={`${num((s.sd / Math.abs(s.mean)) * 100, 0)}%`}
                  help="Coefficient of variation — spread relative to the average. Lower is more consistent."
                />
              )}
              <Stat
                label={windowLabel ? `Readings · ${windowLabel}` : "Readings"}
                value={s.n.toLocaleString()}
                help="Every reading in this window."
              />
            </div>
          </Disclosure>
        )}

        {!sparse && (
          <Disclosure label="Distribution & patterns" forceOpen={forPrint}>
            <Histogram
              title={bp ? "Systolic distribution" : undefined}
              bins={histogramFromSummary((cumulative ? daily?.histogram : s.histogram) ?? [])}
              total={cumulative ? daily?.days_logged : s.n}
              low={low}
              high={high}
              unit={unit}
            />
            {bp && v2 && (
              <Histogram
                title="Diastolic distribution"
                bins={histogramFromSummary(v2.histogram ?? [])}
                total={v2.n}
                low={band.value2Low ?? null}
                high={band.value2High ?? null}
                unit={unit}
              />
            )}
            {!cumulative && (
              <PatternBars title={bp ? "Systolic by time of day" : "By time of day"} buckets={partOfDayFromSummary(s.by_hour ?? [])} unit={unit} />
            )}
            {bp && v2 && (
              <PatternBars title="Diastolic by time of day" buckets={partOfDayFromSummary(v2.by_hour ?? [])} unit={unit} />
            )}
            <PatternBars
              title={cumulative ? "Average by weekday" : bp ? "Systolic by weekday" : "By weekday"}
              buckets={weekdayFromSummary((cumulative ? daily?.by_weekday : s.by_weekday) ?? [])}
              unit={unit}
            />
            {bp && v2 && (
              <PatternBars title="Diastolic by weekday" buckets={weekdayFromSummary(v2.by_weekday ?? [])} unit={unit} />
            )}
            {/* The reference tables are adults' (18 and over). */}
            {!cumulative && adultBmiBands && <PercentileInsight metric={metric} s={s} sex={sex} ageYears={ageYears} />}
          </Disclosure>
        )}
      </CardContent>
    </Card>
  );
}

/**
 * Population-percentile block — where the person's typical value (the summary's MEDIAN over
 * every reading) sits against an age/sex reference. Population context, not a diagnosis.
 */
function PercentileInsight({
  metric,
  s,
  sex,
  ageYears,
}: {
  metric: MetricType;
  s: SeriesSummary;
  sex?: PctSex | null;
  ageYears?: number | null;
}) {
  if (sex == null || ageYears == null) return null;
  const defs = percentileDefsFor(metric);
  if (defs.length === 0) return null;

  const rows = defs
    .map((def) => {
      const typical = def.component === "value2" ? s.value2?.median ?? null : s.median ?? null;
      if (typical == null) return null;
      const p = percentileFor(def, sex, ageYears, typical);
      if (p == null) return null;
      return { key: `${def.metric}:${def.component}`, def, typical, pct: p };
    })
    .filter((r): r is NonNullable<typeof r> => r !== null);
  if (rows.length === 0) return null;

  const who = `${ageYears}-year-old ${sex === "male" ? "man" : "woman"}`;
  return (
    <div className="space-y-2">
      <p className="text-xs font-medium text-muted-foreground">Compared with others your age</p>
      {rows.map(({ key, def, typical, pct: p }) => (
        <div key={key} className="space-y-1">
          <p className="text-sm">
            {def.label} of{" "}
            <span className="font-medium tabular-nums">
              {num(typical)} {def.unit}
            </span>{" "}
            is around the{" "}
            <span className="font-medium">{ordinal(p)} percentile</span> for a {who}.
          </p>
          <div
            className="relative h-2 rounded-full bg-muted"
            role="img"
            aria-label={`${def.label} at the ${ordinal(p)} percentile for a ${who}`}
          >
            <div
              className="absolute top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-background bg-primary"
              style={{ left: `${p}%` }}
            />
          </div>
        </div>
      ))}
    </div>
  );
}

/** A small labelled bar chart for pattern breakdowns (time-of-day, weekday). */
function PatternBars({ title, buckets, unit }: { title: string; buckets: Bucket[]; unit: string }) {
  const active = buckets.filter((b) => b.count > 0);
  if (active.length < 2) return null;
  const max = Math.max(...active.map((b) => b.mean), 1);
  return (
    <div className="space-y-1.5">
      <p className="text-xs font-medium text-muted-foreground">{title}</p>
      {/* min-h rather than a fixed height: value label + bar + axis label. */}
      <div
        className="flex items-end gap-1.5"
        style={{ minHeight: 96 }}
        role="img"
        aria-label={`${title}: average ${unit ? `${unit} ` : ""}per bucket — ${active
          .map((b) => `${b.label} ${num(b.mean)}`)
          .join(", ")}.`}
      >
        {buckets.map((b) => (
          <div key={b.label} className="flex flex-1 flex-col items-center justify-end gap-1">
            <span className="text-[10px] tabular-nums text-muted-foreground">
              {b.count ? num(b.mean) : "—"}
            </span>
            <div
              className={cn("w-full rounded-t", b.count ? "bg-primary/60" : "bg-transparent")}
              style={{ height: `${(b.mean / max) * 56}px` }}
              title={`${b.label}: ${b.count ? `${num(b.mean)}${unit ? ` ${unit}` : ""} (n=${b.count})` : "no data"}`}
            />
            <span className="text-center text-[10px] leading-tight text-muted-foreground">
              {b.label}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

/** Horizontal stacked bar: the server's below / within / above shares of the resolved target. */
function RangeBar({
  dist,
  title,
  low,
  high,
  unit,
  caption,
}: {
  dist: { below: number; within: number; above: number } | null;
  /** The response's share method ("Time-weighted …", "Share of readings", …). */
  title: string;
  low: number | null;
  high: number | null;
  unit: string;
  caption?: string;
}) {
  if (!dist) return null;
  const seg = [
    { pct: dist.below, color: "bg-sky-400", label: `Below${low != null ? ` ${formatReadingValue(low)}${unit ? ` ${unit}` : ""}` : ""}` },
    { pct: dist.within, color: "bg-emerald-500", label: RangeCopy.WITHIN },
    { pct: dist.above, color: "bg-amber-400", label: `Above${high != null ? ` ${formatReadingValue(high)}${unit ? ` ${unit}` : ""}` : ""}` },
  ].filter((s) => s.pct > 0);
  return (
    <div className="space-y-1.5">
      <p className="text-xs font-medium text-muted-foreground">{title}</p>
      <div className="flex h-3 w-full overflow-hidden rounded-full">
        {seg.map((s) => (
          <div key={s.label} className={s.color} style={{ width: `${s.pct}%` }} title={`${s.label}: ${s.pct}%`} />
        ))}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {seg.map((s) => (
          <span key={s.label} className="inline-flex items-center gap-1.5">
            <span className={cn("inline-block size-2 rounded-full", s.color)} />
            {s.label} {s.pct}%
          </span>
        ))}
      </div>
      {caption && <p className="text-xs text-muted-foreground">{caption}</p>}
    </div>
  );
}

/** The server's value histogram (where readings cluster), with the resolved band shaded. */
function Histogram({
  title = "Distribution",
  bins,
  total,
  low,
  high,
  unit,
}: {
  /** The visible title AND the start of the text alternative. */
  title?: string;
  bins: { x0: number; x1: number; count: number }[];
  /** True count over every reading in the window. */
  total?: number;
  low: number | null;
  high: number | null;
  unit: string;
}) {
  if (bins.length < 2) return null;
  const n = total ?? bins.reduce((a, b) => a + b.count, 0);
  const maxCount = Math.max(...bins.map((b) => b.count), 1);
  const inBand = (b: { x0: number; x1: number }) =>
    (low == null || b.x1 >= low) && (high == null || b.x0 <= high);
  const peak = bins.reduce((a, b) => (b.count > a.count ? b : a), bins[0]);
  return (
    <div className="space-y-1.5">
      <p className="text-xs font-medium text-muted-foreground">{title}</p>
      <div className="flex">
        {/* Y-axis title (rotated) — every chart labels both axes. */}
        <span
          className="mr-1 self-center text-[10px] text-muted-foreground [writing-mode:vertical-rl] [transform:rotate(180deg)]"
          aria-hidden
        >
          Readings
        </span>
        <div
          className="flex h-24 flex-1 gap-0.5"
          role="img"
          aria-label={`${title} of ${n.toLocaleString()} readings from ${bins[0].x0.toFixed(0)} to ${bins[bins.length - 1].x1.toFixed(0)}${unit ? ` ${unit}` : ""}, most often around ${peak.x0.toFixed(0)}–${peak.x1.toFixed(0)}.`}
        >
          {bins.map((b, i) => (
            <div
              key={i}
              className="flex flex-1 flex-col items-center justify-end"
              title={`${b.x0.toFixed(1)}–${b.x1.toFixed(1)}: ${b.count}`}
            >
              <div
                className={cn(
                  "w-full rounded-t",
                  low == null && high == null
                    ? "bg-primary/60"
                    : inBand(b)
                      ? "bg-emerald-500/70"
                      : "bg-muted-foreground/30",
                )}
                style={{ height: `${(b.count / maxCount) * 100}%` }}
              />
            </div>
          ))}
        </div>
      </div>
      <div className="flex justify-between text-[10px] text-muted-foreground">
        <span>{bins[0].x0.toFixed(0)}</span>
        <span className="text-muted-foreground/80">Value{unit ? ` (${unit})` : ""} · taller = more often</span>
        <span>{bins[bins.length - 1].x1.toFixed(0)}</span>
      </div>
    </div>
  );
}

/**
 * The plain-language interpretation for a metric — from the summary only. Categories read the
 * summary's means/latest; shares read the response's server-policy percentages. A figure the
 * summary does not carry (fever or below-95% counts, fixed-band shares) is omitted rather than
 * reduced from drawing points.
 */
function Insights({
  metric,
  s,
  unit,
  low,
  high,
  sparse,
  adultBmiBands,
  growthHref,
}: {
  metric: MetricType;
  s: SeriesSummary;
  unit: string;
  low: number | null;
  high: number | null;
  sparse: boolean;
  adultBmiBands: boolean;
  growthHref?: string | null;
}) {
  const u = unit ? ` ${unit}` : "";
  const within = !sparse && s.percentages ? Math.round(s.percentages.within) : null;
  const latest = s.latest?.value ?? null;

  if (metric === "blood_pressure") {
    if (s.mean == null) return null;
    const sys = Math.round(s.mean);
    const dia = s.value2?.mean != null ? Math.round(s.value2.mean) : null;
    // The category needs a window-mean verdict from the server (enough paired readings).
    const meanReady = (s.verdicts ?? []).some((v) => v.basis === "window_mean");
    // The stages are adults' cut-points: for someone under 18 the summary carries no share below
    // them, and then there is no category either.
    const cat = dia != null && s.bp_below_stage1 ? bpCategory(sys, dia) : null;
    const below = !sparse ? s.bp_below_stage1?.percentage ?? null : null;
    return (
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Stat label="Average BP" value={`${sys}/${dia ?? "—"}${u}`} />
        {meanReady && cat && <Stat label="Category" value={cat.label} tone={cat.tone} />}
        {below != null && (
          <Stat
            label="Below 130/80"
            value={`${Math.round(below)}%`}
            help="Readings with systolic under 130 and diastolic under 80 — below the stage 1 high blood pressure threshold. Fixed guideline cut-offs, not the range shaded on your chart."
          />
        )}
      </div>
    );
  }

  if (metric === "heart_rate") {
    return (
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Stat label="Lowest" value={`${s.min != null ? Math.round(s.min) : "—"}${u}`} />
        <Stat label="Peak" value={`${s.max != null ? Math.round(s.max) : "—"}${u}`} />
      </div>
    );
  }

  if (metric === "weight") {
    if (s.first == null || s.last == null) return null;
    const change = s.last - s.first;
    const days = s.start && s.end ? (Date.parse(s.end) - Date.parse(s.start)) / 86_400_000 : 0;
    // A rate needs a span to divide by.
    const perWeek = days >= 1 && s.n >= 2 ? (change / days) * 7 : null;
    return (
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Stat
          label="Net change"
          value={`${change >= 0 ? "+" : ""}${num(change)}${u}`}
        />
        <Stat
          label="Per week"
          value={perWeek == null ? "—" : `${perWeek >= 0 ? "+" : ""}${num(perWeek)}${u}`}
          help={perWeek == null ? "Needs readings at least a day apart." : undefined}
        />
        <Stat label="Lowest" value={`${num(s.min)}${u}`} />
      </div>
    );
  }

  if (metric === "bmi" && latest != null) {
    // Adult cut-points only: a known child gets the Growth note in place of a category.
    const cat = bmiCategory(latest, !adultBmiBands);
    return (
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Stat label="Latest BMI" value={num(latest)} tone={cat?.tone} />
        {cat ? <Stat label="Category" value={cat.label} tone={cat.tone} /> : <BmiChildNote growthHref={growthHref} />}
      </div>
    );
  }

  if (metric === "temperature") {
    return (
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Stat label="Highest" value={`${num(s.max)}${u}`} />
      </div>
    );
  }

  if (metric === "oxygen_saturation") {
    return (
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Stat label="Lowest SpO₂" value={`${num(s.min)}%`} tone={s.min != null && s.min < 95 ? "text-ochre" : undefined} />
      </div>
    );
  }

  if (metric === "peak_flow") {
    // Asthma action-plan zones are % of PERSONAL BEST over this window (the summary's max).
    const best = s.max;
    if (best == null || best <= 0) return null;
    const p = latest != null ? Math.round((latest / best) * 100) : null;
    const zone =
      p == null
        ? null
        : p >= 80
          ? { label: "Green zone", tone: "text-success" }
          : p >= 50
            ? { label: "Yellow zone", tone: "text-ochre" }
            : { label: "Red zone", tone: "text-destructive" };
    return (
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Stat label="Best (this window)" value={`${Math.round(best)}${u}`} />
        {p != null && <Stat label="Latest vs best" value={`${p}%`} tone={zone?.tone} />}
        {zone && <Stat label="Zone" value={zone.label} tone={zone.tone} />}
      </div>
    );
  }

  if (metric === "inr") {
    // Time in the server-resolved therapeutic range, by the response's own method.
    if (within == null && latest == null) return null;
    return (
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {within != null && low != null && high != null && (
          <Stat
            label={`In range (${formatBand(low, high)})`}
            value={`${within}%`}
            help={summaryMethodLabel(s.range_method) ?? undefined}
            tone={within >= 70 ? "text-success" : within >= 50 ? "text-ochre" : "text-destructive"}
          />
        )}
        {latest != null && <Stat label="Latest INR" value={num(latest, 2)} />}
      </div>
    );
  }

  // Generic (custom metrics + presets without a special block): the server's within-range share.
  if (within == null) return null;
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
      <Stat
        label={`Within your range (${low != null ? formatReadingValue(low) : "–"}–${high != null ? formatReadingValue(high) : "–"})`}
        value={`${within}%`}
        help={summaryMethodLabel(s.range_method) ?? undefined}
        tone={within >= 80 ? "text-success" : within >= 50 ? "text-ochre" : "text-destructive"}
      />
    </div>
  );
}
