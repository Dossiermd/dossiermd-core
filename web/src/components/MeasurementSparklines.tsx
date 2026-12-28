import { measurementForComputation, measurementForDisplay } from "@/lib/units";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useContext, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { FavoriteMetricButton } from "@/components/FavoriteMetricButton";
import { WriteGate } from "@/components/WriteGate";
import { UnitContext } from "@/providers/UnitProvider";
import { dailyTotals } from "@/lib/analytics";
import { api } from "@/lib/api";
import { getSparklineDays } from "@/lib/prefs";
import {
  drawableBand,
  effectiveRange,
  formatBand,
  formatReading,
  isCumulativeMetric,
  isMetricFavorite,
  measurementSeriesKey as seriesKey,
  seriesLabel,
  accountDisplayUnit,
} from "@/lib/schedule";
import { classifyRange, readingStatus } from "@/lib/measurementSummary";
import { busyRetryMs, type HeldMeasurementIndex, isBusy, measurementIndexQuery } from "@/lib/useMeasurementSeries";
import { useReadingPolicies } from "@/lib/useMeasurementSummary";
import {
  TILE_WINDOW_DAYS,
  bucketTileLine,
  lastBucketPerSeries,
  tileBucketsDraw,
  tileBucketsKey,
  tileFetchWindow,
  tileLatestKey,
  tileRawKey,
  tileReadSource,
  tileSeriesKey,
} from "@/lib/tileSeries";
import type { Measurement } from "@/lib/types";
import { useAuth } from "@/providers/AuthProvider";
import { Sparkline } from "@/components/ui/sparkline";
import { cn, formatShortDay } from "@/lib/utils";
import { rangeVerdictLabel } from "@/lib/ranges";

const tileLabel = (key: string, latest: Measurement) =>
  `${seriesLabel(key.split("|")[0])}${latest.metric_type === "other" ? ` (${latest.unit || "no unit"})` : ""}`;

/** A tiny dependency-free sparkline of a metric series' recent values. */

/**
 * At-a-glance snapshot of a person's measurements: a tile per metric (the 5 most
 * recently-updated series) with the latest value + a sparkline trend. Tiles link to the
 * detailed Measurements page (PersonPage), or call `onPick` to switch the active metric
 * in place (Measurements page header). Shared by both so they stay identical.
 */
export function MeasurementSparklines({
  familyId,
  memberId,
  onPick,
  className,
  cols,
  variant = "grid",
}: {
  familyId: string;
  memberId: string;
  onPick?: (seriesKey: string, unit?: string) => void;
  className?: string;
  /** Fixed column count (e.g. 3 for the Me vitals card so tiles are wide enough for the
   *  full label + value + range chip). Omit for the responsive snapshot grid. */
  cols?: number;
  /** "panel": filled tiles with a larger figure, the band verdict under it and a bare line —
   *  for a tile set sitting inside a card (the home's "Your vitals"). */
  variant?: "grid" | "panel";
}) {
  // The signed-in account's /me: its unit system re-renders the tiles when Settings changes it.
  const { user } = useAuth();
  const hasUnitContext = useContext(UnitContext) !== null;
  useFormatPreferences();
  const queryClient = useQueryClient();
  const on = !!familyId && !!memberId;
  // Buckets answer first; lib/tileSeries.ts decides whether they can carry these tiles. Until
  // they land, a whole window another card already holds shows straight away.
  const fetchWindow = tileFetchWindow();
  const buckets = useQuery({
    queryKey: tileBucketsKey(familyId, memberId, fetchWindow),
    queryFn: () => api.getMeasurementsDaily(familyId, { member_id: memberId, grain: "day", ...fetchWindow }),
    enabled: on,
  });
  // A failed refresh keeps the buckets it had.
  const drawn = buckets.data ? { coverage: buckets.data.coverage, days: buckets.data.days ?? [] } : null;
  const source = drawn ? tileReadSource(drawn) : buckets.isError ? "index" : null;
  const indexQuery = measurementIndexQuery(familyId, memberId);
  const indexHeld = () => !!queryClient.getQueryData<HeldMeasurementIndex>(indexQuery.queryKey)?.readings.length;
  const latestReadings = useQuery({
    queryKey: tileLatestKey(familyId, memberId),
    queryFn: () => api.listLatestMeasurements(familyId, { member_id: memberId, active_days: TILE_WINDOW_DAYS }),
    enabled: on && source === "buckets",
    // Not while an index is held: each try would turn their read off and on, and so repeat it.
    refetchInterval: ({ state }) => !state.data && isBusy(state.error) && !indexHeld() ? busyRetryMs(state.error) : false,
  });
  // A busy server gets no second read behind its refusal, unless an index is held already: that
  // heads the tiles, so it is kept up to date.
  const indexFallback = latestReadings.isError && !latestReadings.data
    && (!isBusy(latestReadings.error) || indexHeld());
  const index = useQuery({ ...indexQuery, enabled: on && (source === "index" || indexFallback) });
  const bucketsDraw = !!drawn && tileBucketsDraw(drawn);
  const raw = useQuery({
    queryKey: tileRawKey(familyId, memberId),
    queryFn: () => api.listMeasurements(familyId, { member_id: memberId, max_points: 1000 }),
    enabled: on && source === "index" && !bucketsDraw && index.data?.complete === false,
  });
  // Favourited metrics (starred) are pinned into the snapshot regardless of recency.
  const ranges = useQuery({
    queryKey: ["metric-ranges", familyId, memberId],
    queryFn: () => api.listMetricRanges(familyId, memberId),
    enabled: !!familyId && !!memberId,
  });

  // The window the sparklines summarise — a device-local preference (Settings), reactive
  // to changes made in another part of the app.
  const [days, setDays] = useState(getSparklineDays);
  useEffect(() => {
    const sync = () => setDays(getSparklineDays());
    window.addEventListener("mm-prefs", sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener("mm-prefs", sync);
      window.removeEventListener("storage", sync);
    };
  }, []);
  const cutoff = days > 0 ? Date.now() - days * 86_400_000 : 0;

  // With neither the newest readings nor an index, the lines stay and each figure says it is
  // unavailable. Counted, because the next try clears the read's error.
  const headlineRefused = !index.data?.readings.length && (source === "buckets"
    ? !latestReadings.data && latestReadings.errorUpdateCount > 0
    : bucketsDraw && !index.data && index.errorUpdateCount > 0);
  // Each series' last day, for the lines that have no newest reading to head them.
  const standIns = headlineRefused || (index.data?.newestOnly && bucketsDraw) ? lastBucketPerSeries(drawn?.days ?? []) : [];
  // The readings that head bucket lines. Null: the tiles are drawn from readings alone.
  const heads = source === "buckets" && latestReadings.data ? latestReadings.data
    : headlineRefused ? []
      // Without the buckets or the raw window, a dense series still has its latest figure.
      : index.data?.complete === false && (bucketsDraw || (!raw.data && raw.errorUpdateCount > 0)) ? index.data.readings : null;
  const all = heads ? [] : (index.data?.complete ? index.data.readings : raw.data) ?? [];
  const groups = new Map<string, Measurement[]>();
  for (const m of all) {
    const k = tileSeriesKey(m);
    const arr = groups.get(k);
    if (arr) arr.push(m);
    else groups.set(k, [m]);
  }
  // Oldest first, so each series ends on its newest; a reading always replaces a stand-in.
  const newest = new Map([
    ...(heads ? standIns : []),
    ...[...heads ?? []].sort((a, b) => Date.parse(a.measured_at) - Date.parse(b.measured_at)),
  ].map(m => [tileSeriesKey(m), m]));
  const bucketSeries = [...newest.entries()].map(([key, row]) => {
    const unit = accountDisplayUnit(row.metric_type, user);
    const standIn = standIns.includes(row);
    const checkedLatest = standIn ? null
      : unit === null ? measurementForComputation(row) : measurementForDisplay(row, unit);
    const latest = checkedLatest ?? row;
    const { values, count, excluded } = bucketTileLine(bucketsDraw ? drawn.days : [], row, { cutoffMs: cutoff, unit });
    // A UTC bucket is not the person's day, so the headline waits for the account-day summary.
    const accountDayTotal = isCumulativeMetric(latest.metric_type, latest.custom_metric);
    return {
      key,
      label: tileLabel(key, latest),
      unavailable: !checkedLatest || (accountDayTotal && bucketsDraw && values.length === 0), excluded,
      values,
      // Unknown without buckets: the index holds only part of a dense series.
      count: bucketsDraw ? Math.max(count, 1) : null,
      original: row,
      standIn,
      latest,
      latestT: new Date(latest.measured_at).getTime(),
      accountDayTotal,
    };
  });
  const rawSeries = [...groups.entries()]
    .map(([key, rows]) => {
      const sorted = [...rows].sort(
        (a, b) => new Date(a.measured_at).getTime() - new Date(b.measured_at).getTime(),
      );
      const originalLatest = sorted[sorted.length - 1];
      // Checked values in the account's unit, converted once (a custom series keeps its scale).
      const unit = accountDisplayUnit(originalLatest.metric_type, user);
      const project = (m: Measurement) => unit === null ? measurementForComputation(m) : measurementForDisplay(m, unit);
      const checkedLatest = project(originalLatest);
      const checked = sorted.flatMap(m => project(m) ?? []);
      const latest = checkedLatest ?? originalLatest;
      const unavailable = !checkedLatest;
      const excluded = rows.length - checked.length;
      const windowed = checked.filter((m) => new Date(m.measured_at).getTime() >= cutoff);
      // Cumulative metrics (steps/distance/calories) chart as DAILY TOTALS, so the snapshot
      // must too — otherwise the headline shows the last partial reading (~0) while the chart
      // shows the day's total. Aggregate per local day for both the value and the trend.
      const cumulative = isCumulativeMetric(latest.metric_type, latest.custom_metric);
      if (cumulative) {
        const totals = dailyTotals(windowed).map((d) => d.total);
        return {
          key,
          label: tileLabel(key, latest),
          unavailable: unavailable || totals.length === 0, excluded,
          values: totals,
          count: rows.length,
          original: originalLatest,
          standIn: false,
          latest: { ...latest, value: totals[totals.length - 1] ?? latest.value },
          latestT: new Date(latest.measured_at).getTime(),
          accountDayTotal: false,
        };
      }
      // The trend line covers only the configured window; the headline value stays the
      // most recent reading overall.
      return {
        key,
        label: tileLabel(key, latest),
          unavailable, excluded,
        values: windowed.map((m) => m.value),
        count: rows.length,
        original: originalLatest,
        standIn: false,
        latest,
        latestT: new Date(latest.measured_at).getTime(),
        accountDayTotal: false,
      };
    });
  const series = [...bucketSeries, ...rawSeries].sort((a, b) => b.latestT - a.latestT);

  // Favourited series are pinned first (always shown); the rest fill the snapshot by recency.
  const favData = ranges.data;
  const isFav = (s: (typeof series)[number]) =>
    isMetricFavorite(favData, s.latest.metric_type, s.latest.custom_metric);
  const favourites = series.filter(isFav);
  const rest = series.filter((s) => !isFav(s));
  const shown = [...favourites, ...rest].slice(0, Math.max(5, favourites.length));

  // Each shown tile's latest label is judged against the delivered server policy covering it.
  const policyFor = useReadingPolicies(familyId, shown.flatMap((s) => s.standIn ? [] : s.original));

  if (shown.length === 0) {
    // Refused with nothing to draw: say so until it answers. Never the raw window instead.
    return source === "index" && !index.data && isBusy(index.failureReason ?? index.error)
      ? <p className="text-sm text-muted-foreground">Latest readings unavailable. Trying again shortly.</p>
      : null;
  }

  const panel = variant === "panel";
  const tileClass = panel
    ? "block h-full rounded-[14px] bg-background p-3 text-left transition-colors hover:bg-muted sm:rounded-2xl sm:px-4 sm:py-3.5"
    : "block rounded-lg border bg-card p-3 text-left transition-colors hover:bg-muted";

  const gridCols =
    cols === 3
      ? "grid-cols-1 sm:grid-cols-3"
      : cols === 2
        ? "grid-cols-1 min-[360px]:grid-cols-2"
        : "grid-cols-2 sm:grid-cols-3 lg:grid-cols-5";
  return (
    <div className={cn("grid", panel ? "gap-3" : "gap-2", gridCols, className)}>
      {shown.map((s) => {
        // Reference-band status (design: a dot + "Normal · low–high" under the sparkline).
        // The band and the verdict come from the SERVER-RESOLVED policy of a summary
        // covering this latest reading (personal → eligible condition → general, resolved on the
        // server), projected into the shown unit. Without an eligible policy: no status.
        const policy = policyFor(s.original);
        const resolved = effectiveRange(
          policy.status === "ready" ? policy.summary.resolved_range : null,
          s.latest.metric_type,
          s.latest.unit,
        );
        const eff = drawableBand(resolved);
        const range =
          typeof eff.low === "number" && typeof eff.high === "number"
            ? { low: eff.low, high: eff.high }
            : null;
        const dayTotal = policy.status === "ready" ? policy.summary.daily_totals?.total ?? null : null;
        const cumulative = isCumulativeMetric(s.latest.metric_type, s.latest.custom_metric);
        // The summary's total covers every reading of the account day, which a decimated raw
        // payload does not. A raw tile keeps its own sum if no summary answers; a bucket tile
        // has only a UTC bucket, so it waits and then says the total is unavailable.
        const v = cumulative ? dayTotal ?? (s.accountDayTotal ? Number.NaN : s.latest.value) : s.latest.value;
        const totalMissing = s.accountDayTotal && dayTotal === null;
        const totalPending = totalMissing && policy.status === "unavailable" && policy.pending === true;
        const unavailable = s.unavailable || (totalMissing && !totalPending);
        let status: { label: string; tone: "sage" | "ochre" } | null = null;
        if (!unavailable && Number.isFinite(v)) {
          // A daily total is judged as the tile's figure; every other tile judges its latest
          // reading's own canonical values (BP: both values, high wins a split).
          const verdict = cumulative
            ? resolved ? classifyRange(v, null, resolved) : null
            : readingStatus(s.original, policy);
          status =
            verdict === "low"
              ? { label: rangeVerdictLabel("low"), tone: "ochre" }
              : verdict === "high"
                ? { label: rangeVerdictLabel("high"), tone: "ochre" }
                : verdict === "normal"
                  ? { label: rangeVerdictLabel("normal"), tone: "sage" }
                  : null;
        }
        const title = (
          <p className={cn("truncate text-muted-foreground pr-9", panel ? "text-[12.5px] font-semibold" : "text-xs")}>
            {s.label}
          </p>
        );
        const figure = s.standIn ? <p className="text-xs text-muted-foreground">Latest reading unavailable</p> : unavailable ? <p className="text-xs text-muted-foreground">{s.excluded > 0 ? `Latest unavailable · ${s.excluded} excluded from calculations` : measurementForComputation(s.original) ? "Latest total unavailable in this window" : "Latest unavailable. Unit needs review."}</p> : totalPending ? <p className={cn("font-serif font-semibold leading-tight", panel ? "text-[22px] sm:text-[25px]" : "text-xl")}>—</p> : (() => {
          // Split "117/75 mmHg" → big "117/75" + small muted "mmHg" so the figure reads as
          // the dominant serif number and the long unit never truncates it.
          const reading = formatReading(cumulative ? { ...s.latest, value: v } : s.latest);
          const i = reading.lastIndexOf(" ");
          const num = i > 0 ? reading.slice(0, i) : reading;
          const unit = i > 0 ? reading.slice(i + 1) : "";
          return (
            <p
              className={cn(
                "font-serif font-semibold leading-tight tabular-nums",
                // The panel lets a long unit wrap under the figure rather than cut the figure.
                panel ? "flex flex-wrap items-baseline text-[22px] sm:text-[25px]" : "truncate text-xl",
              )}
            >
              {num}
              {unit && (
                <span
                  className={cn(
                    "text-muted-foreground",
                    panel ? "ml-1.5 font-sans text-[12px] font-semibold leading-none" : "ml-0.5 text-xs font-medium",
                  )}
                >
                  {unit}
                </span>
              )}
            </p>
          );
        })();
        const line = s.excluded > 0 ? <p className="text-[11px] leading-snug text-muted-foreground">{s.excluded} excluded from calculations — Unit needs review.</p> : s.values.length < 2 ? (
          // Too few values to draw a line — the primitive would leave an empty box. Say what
          // there is instead, in the sparkline's own footprint so the tile rows stay aligned.
          // "Latest", not "1 reading", when the sparkline window (a Settings preference) is
          // what left the series short. The year only when it isn't this year (in the
          // account's zone) — TWIN: Android/iOS `fmtShortDay`.
          <p className="h-8 truncate text-[10px] leading-8 text-muted-foreground">
            {/* A refused headline has only a UTC bucket, which is not the reading's own day. */}
            {!s.standIn && `${s.count === 1 ? "1 reading" : "Latest"} · ${formatShortDay(s.latestT, Date.now())}`}
          </p>
        ) : panel ? (
          <Sparkline
            values={s.values}
            area={false}
            tone={status ? status.tone : "primary"}
            className="mt-2 h-9"
          />
        ) : (
          <Sparkline values={s.values} />
        );
        const verdict =
          status ? (
            <div className={cn("flex items-center gap-1.5", panel ? "flex-wrap gap-y-0" : "mt-1.5")}>
              {!panel && (
                <span
                  className={cn(
                    "size-1.5 shrink-0 rounded-full",
                    status.tone === "sage" ? "bg-sage" : "bg-ochre",
                  )}
                />
              )}
              <span
                className={cn(
                  "font-semibold",
                  panel ? "text-[12px] font-bold" : "text-[10px]",
                  status.tone === "sage" ? "text-sage" : "text-ochre",
                )}
              >
                {status.label}
              </span>
              <span
                className={cn(
                  !panel && "truncate",
                  panel
                    ? cn("text-[12px] font-bold", status.tone === "sage" ? "text-sage" : "text-ochre")
                    : "text-[10px] text-ink-3",
                )}
              >
                {/* A BP verdict reacts to either value, so the band beside it names both —
                    "High · 90–120" under 118/95 read as a bug. TWIN: Android/iOS `sparkStatus`. */}
                {range ? (s.latest.metric_type === "blood_pressure"
                  ? formatBand(range.low, range.high, eff.value2Low, eff.value2High)
                  : formatBand(range.low, range.high)) : null}
              </span>
            </div>
          ) : (
            // No eligible policy: keep the row aligned, and say nothing. The policy change removed the
            // Rising/Falling pill — a sampled sparkline payload is not a window statistic.
            <div className={cn(panel ? "h-[18px]" : "mt-1.5 h-[15px]")} />
          );
        // The panel states the verdict under the figure, then draws the line; the grid tile
        // keeps the line between them.
        const body = panel ? (
          <>
            {title}
            {figure}
            {verdict}
            {line}
          </>
        ) : (
          <>
            {title}
            {figure}
            {line}
            {verdict}
          </>
        );
        const favoriteBtn = (
          <FavoriteMetricButton
            familyId={familyId}
            memberId={memberId}
            metricType={s.latest.metric_type}
            customMetric={s.latest.custom_metric}
            favorite={isFav(s)}
            className={cn("absolute", panel ? "right-0.5 top-0.5" : "right-0.5 top-0.5 bg-card/80")}
          />
        );
        return (
          <div key={s.key} className="relative">
            {onPick ? (
              <button type="button" className={cn(tileClass, "w-full")} onClick={() => onPick(seriesKey(s.latest), s.latest.metric_type === "other" ? s.latest.unit ?? "" : undefined)}>
                {body}
              </button>
            ) : (
              <Link
                to={`/measurements?member=${memberId}&metric=${encodeURIComponent(seriesKey(s.latest))}${s.latest.metric_type === "other" ? `&unit=${encodeURIComponent(s.latest.unit ?? "")}` : ""}` }
                className={tileClass}
              >
                {body}
              </Link>
            )}
            {hasUnitContext ? <WriteGate>{favoriteBtn}</WriteGate> : favoriteBtn}
          </div>
        );
      })}
    </div>
  );
}
