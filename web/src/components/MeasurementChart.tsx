import { useFormatPreferences } from "@/lib/formatPreferences";
import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
} from "react";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { extremeReadings, offAxisCaption } from "@/lib/analytics";
import {
  grainAdjective,
  grainLabel,
  grainNoun,
  isolatedPoints,
  SPARSE_READINGS,
  type BucketPoint,
  type Grain,
} from "@/lib/rollup";
import { severityBandFill } from "@/lib/questionnaires";
import { measurementContains, TIME_RANGE_PRESETS, validMeasurementRange, type MeasurementWindow, type TimeRangeSel } from "@/lib/timeRange";
import {
  customMetricLabel,
  formatReading,
  formatReadingValue,
  metricLabel,
  metricUnit,
} from "@/lib/schedule";
import { laneAriaLabel, laneDetailFor, lanesInView, type RegimenLane } from "@/lib/regimenOverlay";
import { PER_POINT_RANGES_SPOKEN, type LabPointRange } from "@/lib/labs";
import { countedInDayTotal } from "@/lib/dayTotals";
import { axisLeftPad, formatTick, niceTicks, tickDecimals, weekOfDayNames } from "@/lib/chartAxis";
import { addDaysIso, cn, effectiveTimeZone, formatDate, formatDateTime, isoDateInZone, zonedHhmm, zonedIso } from "@/lib/utils";

const H = 208;
// Regimen lane strip (rendered as a sibling svg below the plot; see `regimenLanes`).
const LANE_H = 22;
const LANE_GAP = 6;
// Extra bottom room for the X-axis title under the date ticks.
const PAD = { top: 16, right: 16, bottom: 44, left: 48 };
const DAY = 86_400_000;

// Quick-pick windows — the shared presets (7D/14D/30D/90D/1Y/All). Custom range and
// drag-to-zoom override these. Same list the shared TimeRangeChips selector uses.
const PRESETS = TIME_RANGE_PRESETS;

/** Whole days as bars judged against `target`: days `onTarget` take the tone's full colour, the
 *  rest a muted one. Twin: Android `DayBars` (ui/PersonScreen.kt), iOS `DayBars`. */
export interface DayBars {
  tone: "primary" | "steel";
  onTarget: (value: number) => boolean;
}
const DAY_BAR_FILL = {
  primary: { met: "fill-primary", missed: "fill-primary/45" },
  steel: { met: "fill-steel", missed: "fill-steel/45" },
};
/** At most this many day bars are read out one by one. */
const SPOKEN_DAY_BARS = 31;

/** A small dependency-free SVG line chart for one metric's series over time.
 *  Fills its container width (measured), 1:1 with the viewBox so text stays crisp.
 *  For blood pressure (paired) it draws both systolic and diastolic lines.
 *
 *  Time controls (shared by every usage — measurements, sleep, labs):
 *   - preset windows (7D/14D/30D/90D/1Y/All) + a custom from/to date range;
 *   - drag across the plot to zoom into a span; double-click or "Reset" to zoom out.
 *  Filtering is client-side over `data`; pass `onRangeChange` to also drive a
 *  server-side fetch of just the visible window (see MeasurementsCard) so huge
 *  histories don't all load at once. */
export function MeasurementChart({
  data,
  defaultPreset,
  range,
  showControls = true,
  refLow,
  refHigh,
  ref2Low,
  ref2High,
  target,
  yDomain,
  scoreBands,
  discrete = false,
  refLabel = "your range",
  pointRanges,
  dateOnly = false,
  onRangeChange,
  annotations,
  annotationsUntil,
  activityRanges,
  regimenLanes,
  cumulative = false,
  cumulativeBars = true,
  dayBars,
  breakGapMs,
  trendLine = false,
  spokenTrend = false,
  grain = "raw",
  readingCount,
  domain,
  measurementWindow,
  xLabel = "Date",
  yLabel,
  seriesLabel: seriesLabelProp,
  formatValue,
  formatAxisTick = formatValue,
  formatValueIncludesUnit = true,
  minSpan,
  dateOpts,
}: {
  // Plain readings, or bucket points (mean + the bucket's exact min/max) when `grain` says
  // the series is aggregated — `BucketPoint` is a Measurement with those extremes optional.
  data: BucketPoint[];
  // Axis titles. yLabel defaults to the series unit; xLabel defaults to "Date". Pass a
  // fuller label (e.g. "Glucose (mmol/L)") where the caller knows the metric name.
  xLabel?: string;
  yLabel?: string;
  // Name for the legend + aria-label. Defaults to the metric's own label, humanising a
  // custom-metric key. Pass it when the caller already HAS the display name and the
  // humaniser would mangle it — "PHQ-9" otherwise renders as "Phq 9" — or when the caller
  // adapts NON-metric data into this chart (lab analytes ride `metric_type` as a cast, so
  // without it the accessible name leaks a raw key like "hba1c over time").
  seriesLabel?: string;
  // Renders readings in tooltips, captions, text alternatives and (by default) axis ticks. Without it a
  // duration series prints its raw number ("7.5 h") while the rest of the page says "7h 32m" —
  // the same quantity in two formats on one screen.
  formatValue?: (v: number) => string;
  // Lab readings have clinical precision; their axis ticks retain chartAxis precision instead.
  // Null opts out of formatValue for ticks without changing the reading formatter.
  formatAxisTick?: ((v: number) => string) | null;
  // Existing duration formatters include units; numeric lab formatters return only the number.
  formatValueIncludesUnit?: boolean;
  // Smallest y-axis span to show, in the series' own unit. Use it when the meaningful change
  // has a known size (BBT's ~0.3 °C ovulation shift) so noise doesn't fill the plot.
  minSpan?: number;
  // Date format for the "Latest …" caption. Defaults to the account's numeric format; pass the
  // page's own convention where the surrounding text uses one, so a single screen doesn't show
  // the same date two different ways.
  dateOpts?: Intl.DateTimeFormatOptions;
  defaultPreset?: string;
  // Controlled window: when set, a parent owns the selector (via the shared TimeRangeChips)
  // and the chart's visible window follows this — including a custom start/end range. Takes
  // precedence over the internal preset state; drag-to-zoom still overrides locally.
  range?: TimeRangeSel;
  // Count/cumulative metrics (steps, calories burned, active minutes, distance…) where a
  // line of raw readings + a "normal range" band is meaningless. Instead, readings are
  // summed per calendar day and drawn as bars (one per day), and the band is suppressed.
  cumulative?: boolean;
  // A cumulative series draws bars by default; pass false for the editorial line + soft-area
  // rendering instead (e.g. Nutrition Trends' daily calorie/nutrient totals — a dashed target
  // line reads naturally against a line, not a bar). Twin: Android `cumulativeBars`.
  cumulativeBars?: boolean;
  // A cumulative series drawn as one bar per day against `target`. Pass a custom `range` to span
  // every day of the window, logged or not; a window of about a week names each day. The caller
  // draws the key. Twin: Android / iOS `dayBars`.
  dayBars?: DayBars;
  // Override the adaptive line/area/band break threshold (`max(2h, 4× the typical gap)`,
  // tuned for irregular continuous readings) with a fixed one. A day-cadence series (like
  // Nutrition Trends, after unlogged days are OMITTED rather than zero-filled) needs a fixed
  // threshold: the adaptive rule scales to whatever cadence is actually present, so a single
  // missing day among mostly-adjacent ones stays under it and bridges as a straight line/area
  // instead of breaking. Twin: Android `chartGapThreshold`'s `breakGapMs` param.
  breakGapMs?: number;
  // Hide the preset/custom-range row (e.g. when the parent already owns a window
  // selector, like the Sleep page). Drag-to-zoom stays available regardless.
  showControls?: boolean;
  // A shaded "normal" band [refLow, refHigh] and/or a dashed target line. There is no
  // built-in default any more — a measurement caller passes the SERVER-RESOLVED band from its
  // summary policy (`drawableBand`), and absent/null draws no band. A local typical range can
  // contradict a personal or condition target.
  refLow?: number | null;
  refHigh?: number | null;
  // The band for the SECOND series of a paired metric (BP diastolic), same convention.
  ref2Low?: number | null;
  ref2High?: number | null;
  target?: number | null;
  // Hard-fix the y-axis to a known scale instead of fitting it to the data (+10% padding).
  // For a BOUNDED instrument this is the honest axis: a PHQ-9 runs 0–27, so an axis reading
  // "0.6 → 29.4" makes a maximum score look like it has headroom.
  yDomain?: [number, number];
  // Interpretive regions shaded across the plot, low→high (e.g. an instrument's score bands:
  // 0–4 minimal, 5–9 mild, …). `severity` picks the tint. Without them a score chart shows
  // movement but not the one thing that gives a score meaning — which band it is in.
  scoreBands?: { min: number; max: number; label: string; severity: string | null }[];
  // Point-in-time events rather than a continuous signal: draw a marker per reading and a
  // thin connector, with no area fill. An area between two screening questionnaires taken
  // five days apart implies a continuum that does not exist.
  discrete?: boolean;
  refLabel?: string;
  // Each reading's OWN range, keyed by the `data` item's `id`: a lab trend
  // whose results carry different ranges draws a thin whisker low→high at each result (only the
  // cap for a one-sided range) instead of one band across them all. The bounds join the Y scale
  // like the band, every reading is marked, and the text alternative says so. A caller passes
  // either this or a band. Absent — the default — is byte-identical to today's output.
  // TWIN: Android `ui/PersonScreen.kt` / iOS `UI/MeasurementChart.swift` `pointRanges`.
  pointRanges?: Record<string, LabPointRange>;
  /** Every point is a whole day (a lab result's collection date), placed at `civilNoonIso`: no
   *  label shows a clock time. TWIN: Android / iOS `dateOnly`. */
  dateOnly?: boolean;
  onRangeChange?: (start: Date | null, end: Date | null) => void;
  // Timeline notes — vertical markers at a date with a hover note (e.g. "started insulin").
  annotations?: { id: string; at: string; note: string }[];
  // The END of the window the caller FETCHED, epoch ms. A note after the newest reading but at
  // or before this instant stretches the window's right edge to it, so a note dated "now" is
  // drawn. It must be the fetched window's end: a later instant would draw axis the
  // data doesn't cover. Absent — the default — is byte-identical to today's output.
  annotationsUntil?: number;
  // Activity spans (epoch ms) shaded behind the line — e.g. workouts, to contextualise
  // heart-rate highs/lows (active vs sedentary).
  activityRanges?: { start: number; end: number }[];
  // Medication / supplement timelines drawn as a lane strip BELOW the plot: an active-period
  // bar, start/stop/dose-change marks, and per-day adherence cells. Rendered as a SIBLING svg
  // rather than inside the plot, so it inherits neither the drag-to-zoom hit region nor the
  // plot's role="img" (a nested aria-label there is never announced). Absent — the default —
  // is byte-identical to today's output, which is what keeps the overlay off every share
  // surface without a context check, exactly as `annotations` already does.
  regimenLanes?: RegimenLane[];
  // Overlay a smoothed moving-average line (trailing 7-day window) to show the underlying
  // trend through noisy day-to-day readings.
  trendLine?: boolean;
  // Speak a newer-half vs older-half direction in the text alternative. Measurement
  // callers leave it off — a plotted (possibly decimated) payload is not a window statistic;
  // the scoped summary panel owns measurement interpretation. Complete-domain non-measurement
  // callers opt in explicitly.
  spokenTrend?: boolean;
  // What the points ARE: raw readings, or per-day / per-hour buckets (lib/rollup.ts routing).
  // A bucketed series draws the bucket's EXACT min–max band behind the mean line and says so
  // in the legend + aria-label — a bare mean line at a wide window hides every excursion.
  grain?: Grain;
  // The TRUE number of readings the plotted window holds, when the caller knows it (from the
  // server summary's `n`). A raw chart is fetched with `max_points=1000`, so a dense window ships
  // a decimated payload: the legend/aria said "n = 1000" for 3,948 real readings. When
  // this exceeds the payload length, the legend reports the true count and marks the payload as a
  // sample. Omit for bucketed/aggregated grains (their `n` is already the bucket count).
  readingCount?: number;
  // The window the caller actually FETCHED, epoch ms (`startMs` null = an unbounded "All"
  // start). Only consulted by a RAW-grain chart holding fewer than SPARSE_READINGS points (a few
  // buckets can hold thousands of readings, so they are not sparse): the x-axis
  // then spans [min(startMs ?? first, first), max(endMs, last)] instead of shrinking to the
  // data, so one reading 32 days old sits at its date in a 90-day window rather than as a dot in
  // a ±12-hour void, and every reading gets a marker, as in `discrete`. The plot is
  // padded 3 % each side; the axis labels and the text alternative name the UNPADDED window
  // It must be the FETCHED window, never the selected range — in a coverage fallback
  // those differ, and an axis wider than the data loaded misleads. The one deliberate exception is the offline viewer,
  // which passes its unclamped preset window: an archive is complete on disk, so nothing in that
  // window went unloaded. Pass memoised numbers. Absent — the default — is byte-identical to
  // today's output.
  domain?: { startMs: number | null; endMs: number };
  /** Hard membership, separate from padded/zoomed drawing bounds. */
  measurementWindow?: MeasurementWindow;
}) {
  const formatContext = useFormatPreferences();
  const wrapRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [W, setW] = useState(600);
  const [hover, setHover] = useState<number | null>(null);
  // Which annotation cluster is hovered (for the styled note tooltip).
  const [hoverNote, setHoverNote] = useState<number | null>(null);
  // The chart's own window selection when it owns the selector (uncontrolled). Default to
  // the last 14 days when the chart shows its own controls; when a parent owns the window
  // (showControls=false and no `range`) show all the data it was handed, un-clipped.
  const [sel, setSel] = useState<TimeRangeSel>({
    preset: defaultPreset ?? (showControls ? "14d" : "all"),
  });
  // The effective selection: a controlled `range` from the parent overrides the internal one.
  const effSel = range ?? sel;
  // A drag-selected zoom window [startMs, endMs]; overrides the preset until reset.
  const [zoom, setZoom] = useState<[number, number] | null>(null);
  // In-progress drag in plot pixels (x0 = anchor, x1 = current).
  const [drag, setDrag] = useState<{ x0: number; x1: number } | null>(null);
  // "Focus on usual readings": fit the Y axis to the usual readings. Opt-in, never
  // persisted, and reset when the series changes (below) — data is never off the axis by default.
  const [fit, setFit] = useState(false);
  // The clip that keeps a fitted series inside the plot (an id per chart instance).
  const clipId = useId();

  // Changing the parent-owned window clears any local zoom (so the new window is shown).
  useEffect(() => {
    if (range) setZoom(null);
  }, [range?.preset, range?.start, range?.end, measurementWindow?.start, measurementWindow?.end, measurementWindow?.tz]);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const ro = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width;
      if (w && w > 0) setW(Math.round(w));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // For cumulative metrics, collapse readings to one synthetic per calendar day (the
  // day's sum, from one source per day), stamped at the day's midday, so the chart shows daily totals not raw points.
  const prepared = useMemo(() => {
    const members = measurementWindow ? data.filter(m => measurementContains(Date.parse(m.measured_at), measurementWindow)) : data;
    if (!cumulative) return members;
    const byDay = new Map<string, BucketPoint>();
    const zone = measurementWindow?.tz ?? effectiveTimeZone();
    const dayKey = (m: BucketPoint) => isoDateInZone(m.measured_at, zone) ?? "";
    for (const m of countedInDayTotal(members.filter((m) => m.value != null), dayKey)) {
      const key = dayKey(m);
      if (!key) continue;
      const existing = byDay.get(key);
      if (existing) {
        existing.value += m.value ?? 0;
      } else {
        byDay.set(key, { ...m, value: m.value ?? 0, value2: null, measured_at: zonedIso(key, "12:00", zone) });
      }
    }
    return [...byDay.values()];
  }, [data, cumulative, measurementWindow, formatContext]);

  const sorted = useMemo(
    () =>
      [...prepared].sort(
        (a, b) => new Date(a.measured_at).getTime() - new Date(b.measured_at).getTime(),
      ),
    [prepared],
  );
  // A new series starts unfitted — a caller may hand this same chart another series (the viewer's
  // detail route does) rather than remount it.
  const seriesKey = sorted.length ? `${sorted[0].metric_type}:${sorted[0].custom_metric ?? ""}` : "";
  useEffect(() => setFit(false), [seriesKey]);

  // The visible time window [winMin, winMax]: zoom > sparse domain > custom > preset > full
  // extent. Everything that places a mark in time (annotations, activity spans, the axis date
  // format, bar width, regimen-lane detail) reads this, so the sparse domain reaches all of it.
  // Outside a zoom, the right edge also REACHES the latest chart note at or before
  // `annotationsUntil` — the left edge never moves, so a note can never hide a reading.
  // Twin: android/iOS `latestNoteWithin` + `chartWindow(…, lastNoteMs)`.
  const domainStart = domain?.startMs;
  const domainEnd = domain?.endMs;
  // Sparse: the axis spans the domain below, and every reading gets a marker.
  const sparse =
    grain === "raw" && domainEnd != null && sorted.length > 0 && sorted.length < SPARSE_READINGS;
  // A reading drawn with its own range is marked, so the whisker is read against its dot.
  const anyPointRange = useMemo(
    () => !cumulative && !!pointRanges && sorted.some((m) => {
      const r = pointRanges[m.id];
      return r != null && (r.low != null || r.high != null);
    }),
    [cumulative, pointRanges, sorted],
  );
  const markEvery = discrete || sparse || anyPointRange;
  // A PRIMITIVE, not the array: callers pass a fresh `.map()` of notes on every render, and the
  // view (then the whole chart memo) must not re-run for it.
  const latestNoteMs = useMemo(() => {
    if (annotationsUntil == null || !annotations?.length) return null;
    let best: number | null = null;
    for (const a of annotations) {
      const t = new Date(a.at).getTime();
      if (Number.isFinite(t) && t <= annotationsUntil && (best == null || t > best)) best = t;
    }
    return best;
  }, [annotations, annotationsUntil]);
  const spanEmptyDays = dayBars != null;
  // `labelMin`/`labelMax` are set only by the sparse domain, whose drawn window is padded.
  const view = useMemo<{ winMin: number; winMax: number; labelMin?: number; labelMax?: number }>(() => {
    const dataMin = sorted.length ? new Date(sorted[0].measured_at).getTime() : Date.now() - 7 * DAY;
    const dataMax = sorted.length
      ? new Date(sorted[sorted.length - 1].measured_at).getTime()
      : Date.now();
    if (zoom) return { winMin: zoom[0], winMax: zoom[1] };
    const reach = (edge: number) => (latestNoteMs != null && latestNoteMs > edge ? latestNoteMs : edge);
    if (sparse && domainEnd != null) {
      // A handful of points can't describe a shape, so show WHERE they sit in the window.
      // Neither edge may cut a point the caller handed in: a reading logged after `endMs` was
      // computed, or one from the morning of the first day of a fetch floored to a calendar
      // date, would otherwise vanish from a chart that has almost nothing else to show.
      let lo = Math.min(domainStart ?? dataMin, dataMin);
      let hi = reach(Math.max(domainEnd, dataMax));
      if (lo === hi) {
        lo -= DAY / 2;
        hi += DAY / 2;
      }
      // 3% each side so no point sits on an axis edge — but the labels name the window itself:
      // a label on the padded right edge would name a date in the future.
      const pad = (hi - lo) * 0.03;
      const labelMax = measurementWindow ? Math.min(hi, measurementWindow.endExclusiveMs - 1) : hi;
      return { winMin: lo - pad, winMax: hi + pad, labelMin: lo, labelMax };
    }
    if (measurementWindow) {
      // The account window bounds the axis, and inside it the axis follows the data — the rule
      // the presets always had, so neither edge draws a stretch of empty days. Labels stop
      // before the exclusive end, which names the next day. Twin: android/iOS chartWindow.
      const { startMs, endExclusiveMs } = measurementWindow;
      if (!sorted.length) return { winMin: startMs, winMax: endExclusiveMs, labelMax: endExclusiveMs - 1 };
      const hi = reach(Math.min(endExclusiveMs, dataMax));
      return { winMin: Math.max(startMs, dataMin), winMax: hi, labelMax: Math.min(hi, endExclusiveMs - 1) };
    }
    if (effSel.preset === "custom" && effSel.start && effSel.end) {
      // A date field accepts a six-digit year, which is no date: a window that holds nothing.
      if (!validMeasurementRange(effSel)) return { winMin: Number.NaN, winMax: Number.NaN };
      // The days as DISPLAYED (the zone `formatDate` and whole-day points use), not the device's.
      const s = Date.parse(zonedIso(effSel.start, "00:00", effectiveTimeZone()));
      const e = Date.parse(zonedIso(effSel.end, "23:59", effectiveTimeZone())) + 59_000;
      const lo = Math.min(s, e);
      const hi = Math.max(s, e);
      // Clamp to the data we actually HAVE — the same rule the presets above already follow.
      // Without it, a year-wide custom range over a coverage-clamped 30-day fetch drew a
      // year of axis with the readings squeezed into the right edge, and dragging to zoom
      // into the advertised-but-empty stretch answered "No readings in this range" for a
      // period the person genuinely has data for.
      // With no data at all, keep the chosen range so the empty state is honest about it.
      if (!sorted.length || spanEmptyDays) return { winMin: lo, winMax: hi };
      return { winMin: Math.max(lo, dataMin), winMax: reach(Math.min(hi, dataMax)) };
    }
    const days = PRESETS.find((p) => p.key === effSel.preset)?.days;
    if (days != null) {
      // Anchor the window on the latest reading (not "now") and clamp its start to the first
      // reading — so e.g. the default 14D shows the last 14 days OF DATA, or the whole series
      // when it's shorter ("14D or max, whichever is less"), never an empty stretch of axis.
      // Counted in calendar days, so a clock change never cuts off a whole-day point at the edge.
      const start = Date.parse(zonedIso(
        addDaysIso(isoDateInZone(dataMax, effectiveTimeZone())!, -days), zonedHhmm(new Date(dataMax).toISOString()), effectiveTimeZone()));
      return { winMin: Math.max(start, dataMin), winMax: reach(dataMax) };
    }
    return { winMin: dataMin, winMax: reach(dataMax) }; // "all"
  }, [sorted, effSel.preset, effSel.start, effSel.end, zoom, sparse, domainStart, domainEnd, latestNoteMs, measurementWindow, formatContext, spanEmptyDays]);

  // Tell a parent the visible window changed (e.g. to refetch just that span).
  useEffect(() => {
    onRangeChange?.(new Date(view.winMin), new Date(view.winMax));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view.winMin, view.winMax]);

  // The shaded "normal" band: only an explicit numeric range from the parent (a server-resolved
  // measurement band, or e.g. a lab analyte's reference range). No local default.
  const band = useMemo(() => {
    if (cumulative) return null; // no "normal range" for daily totals
    if (typeof refLow === "number" && typeof refHigh === "number") {
      return { low: refLow, high: refHigh };
    }
    return null;
  }, [refLow, refHigh, cumulative]);

  // The SECOND band, for a paired metric's second series (BP diastolic). `band` above is the
  // systolic one; shading only it across a plot holding both series put every normal
  // diastolic below "your range".
  const band2 = useMemo(() => {
    if (cumulative || band === null) return null;
    if (typeof ref2Low === "number" && typeof ref2High === "number") {
      return { low: ref2Low, high: ref2High };
    }
    return null;
  }, [ref2Low, ref2High, cumulative, band]);

  const chart = useMemo(() => {
    const pts = sorted.filter((m) => {
      const t = new Date(m.measured_at).getTime();
      return t >= view.winMin && t <= view.winMax;
    });
    if (pts.length === 0) return null;
    const paired = pts.some((m) => m.value2 != null);
    const values = pts.flatMap((m) => [
      m.value,
      ...(m.value2 != null ? [m.value2] : []),
      // A bucket's extremes must fit in the domain — they're the whole point of the band.
      ...(m.bucketMin != null ? [m.bucketMin] : []),
      ...(m.bucketMax != null ? [m.bucketMax] : []),
    ]);
    // Bars read from a zero baseline, so keep 0 in range.
    if (cumulative) values.push(0);
    // Each visible reading's own range, in plot order (the whiskers below).
    const ranged = cumulative || !pointRanges ? [] : pts.flatMap((m) => {
      const r = pointRanges[m.id];
      if (r == null || (r.low == null && r.high == null)) return [];
      return [{ id: m.id, t: new Date(m.measured_at).getTime(), low: r.low, high: r.high }];
    });
    // Keep the band + target (and each reading's own range) inside the visible y-range so
    // they're always shown — the scale only, never the stated range of the readings.
    const refs = [
      ...(band ? [band.low, band.high] : []),
      ...(band2 ? [band2.low, band2.high] : []),
      ...ranged.flatMap((r) => [r.low, r.high].filter((v): v is number => v != null && Number.isFinite(v))),
      ...(typeof target === "number" ? [target] : []),
    ];
    values.push(...refs);
    // The Y domain over a set of values — run over every value, and again over the usual ones
    // for "Focus on usual readings" below.
    const domainOf = (vals: number[]): [number, number] => {
      let min = Math.min(...vals);
      let max = Math.max(...vals);
      // A count/cumulative metric (steps, distance, water…) can't be negative, so the 10%
      // domain padding below must never push the axis under zero — a hydration chart was
      // labelling its floor "-186.8" ml. Only the AXIS FLOOR is clamped (values/bars are
      // untouched), and only when the series itself is non-negative, so odd data still plots.
      const clampFloorToZero = cumulative && min >= 0;
      if (min === max) {
        min -= 1;
        max += 1;
      }
      const pad = (max - min) * 0.1;
      min -= pad;
      max += pad;
      // Some series carry a signal of a known size — BBT's biphasic shift is ~0.3 °C. Scaling
      // the axis tightly to the data makes ordinary measurement noise fill the plot and read as
      // dramatic movement, so a caller can demand a minimum visible span and have the domain
      // grown symmetrically around the data.
      if (minSpan && max - min < minSpan) {
        const grow = (minSpan - (max - min)) / 2;
        min -= grow;
        max += grow;
      }
      if (clampFloorToZero) min = Math.max(0, min);
      // A caller-supplied domain is the instrument's own scale and wins over every heuristic
      // above — no padding, no minSpan growth, no floor clamp.
      if (yDomain) {
        min = yDomain[0];
        max = yDomain[1];
      }
      return [min, max];
    };
    const full = domainOf(values);
    // "Focus on usual readings". Only a raw, non-cumulative chart on no fixed scale:
    // a bucket's min–max band exists to show excursions, clamping a bar from zero truncates a
    // total, and a yDomain is the instrument's own honest axis. Fences are PER SERIES — pooled,
    // BP's systolic and diastolic are bimodal and hide a systolic typo. A flagged series
    // contributes its usual extent instead of its values; bands and target stay in.
    // Twin: Android `ui/PersonScreen.kt` / iOS `UI/MeasurementChart.swift` MeasurementChart.
    const eligible = grain === "raw" && !cumulative && !yDomain;
    const finite = (v: number | null | undefined): v is number => v != null && Number.isFinite(v);
    const ex1 = eligible ? extremeReadings(pts.map((m) => m.value).filter(finite)) : null;
    const ex2 = eligible && paired ? extremeReadings(pts.map((m) => m.value2).filter(finite)) : null;
    let fitted = full;
    // READINGS (a BP reading counts once) with a value past each end of the fitted axis.
    let offAbove = 0;
    let offBelow = 0;
    if (ex1 || ex2) {
      fitted = domainOf([
        ...(ex1 ? [ex1.typicalMin, ex1.typicalMax] : pts.map((m) => m.value)),
        ...(ex2 ? [ex2.typicalMin, ex2.typicalMax] : pts.map((m) => m.value2).filter(finite)),
        ...refs,
      ]);
      for (const m of pts) {
        const vs = [m.value, m.value2].filter(finite);
        if (vs.some((v) => v > fitted[1])) offAbove += 1;
        if (vs.some((v) => v < fitted[0])) offBelow += 1;
      }
    }
    // Offered only when the fitted axis would actually leave a reading off it.
    const canFit = offAbove + offBelow > 0;
    const fitOn = fit && canFit;
    const [min, max] = fitOn ? fitted : full;
    let tMin = view.winMin;
    let tMax = view.winMax;
    if (tMin === tMax) {
      tMin -= DAY / 2;
      tMax += DAY / 2;
    }
    // What the axis ends and the text alternative NAME: the scale's own ends, except on a padded
    // sparse window, where they name the window before its pad.
    const labelMin = view.labelMin ?? tMin;
    const labelMax = view.labelMax ?? tMax;
    // Ticks on round numbers, and a left pad wide enough for their labels. Both used to be
    // fixed: three ticks at 0/0.5/1 of the range (so a step chart read "14304.4 steps") and a
    // constant 48px pad that five-digit labels ran back past, colliding with the rotated axis
    // title.
    const allInteger = pts.every((m) => m.value == null || Number.isInteger(m.value));
    const ticks = niceTicks(min, max, 5, allInteger && max - min >= 4);
    const decimals = tickDecimals(ticks);
    const tickLabels = ticks.map((t) => formatAxisTick ? formatAxisTick(t) : formatTick(t, decimals));
    const padLeft = axisLeftPad(tickLabels, true);

    const plotW = W - padLeft - PAD.right;
    const x = (t: number) => padLeft + ((t - tMin) / (tMax - tMin)) * plotW;
    const y = (v: number) => PAD.top + (1 - (v - min) / (max - min)) * (H - PAD.top - PAD.bottom);
    // For marks that must stay on a fitted axis (the hover dot); the value they label is not moved.
    const yc = fitOn ? (v: number) => y(Math.min(max, Math.max(min, v))) : y;
    // Break the line across long gaps (e.g. a watch taken off overnight) so we don't draw a
    // misleading straight jump between clusters. Threshold = max(2h, 4× the typical gap), or
    // [breakGapMs] verbatim when the caller passes one; a gap over it starts a new subpath (M)
    // instead of connecting (L). Dots still show.
    const times = pts.map((m) => new Date(m.measured_at).getTime());
    const gaps = times.slice(1).map((t, i) => t - times[i]).sort((a, b) => a - b);
    const medianGap = gaps.length ? gaps[Math.floor(gaps.length / 2)] : 0;
    // TWIN: Android PersonScreen.kt / iOS MeasurementChart.swift. Missing buckets are gaps.
    const gapThreshold = breakGapMs ?? (grain === "day" ? 1.5 * 86_400_000 : grain === "hour" ? 1.5 * 3_600_000 : Math.max(2 * 60 * 60 * 1000, medianGap * 4));
    const line = (key: "value" | "value2") => {
      const ps = pts.filter((m) => m[key] != null);
      let prevT: number | null = null;
      return ps
        .map((m) => {
          const t = new Date(m.measured_at).getTime();
          const cmd = prevT == null || t - prevT > gapThreshold ? "M" : "L";
          prevT = t;
          return `${cmd} ${x(t)} ${y(m[key] as number)}`;
        })
        .join(" ");
    };
    // The bucket min–max band: one filled polygon per contiguous run (max edge out, min edge
    // back), split on the same long gaps as the line so an off-watch stretch isn't filled in.
    const bandPaths = (): string[] => {
      const out: string[] = [];
      let run: typeof pts = [];
      const flush = () => {
        if (run.length === 1) {
          // A lone bucket (both neighbours missing) still shows its spread — as a hairline,
          // so an isolated day with a wide range isn't reduced to its mean.
          const cx = x(new Date(run[0].measured_at).getTime());
          const [yTop, yBot] = [y(run[0].bucketMax as number), y(run[0].bucketMin as number)];
          out.push(`M ${cx - 0.75} ${yTop} L ${cx + 0.75} ${yTop} L ${cx + 0.75} ${yBot} L ${cx - 0.75} ${yBot} Z`);
        }
        if (run.length >= 2) {
          const top = run.map((m) => `L ${x(new Date(m.measured_at).getTime())} ${y(m.bucketMax as number)}`);
          const bottom = [...run]
            .reverse()
            .map((m) => `L ${x(new Date(m.measured_at).getTime())} ${y(m.bucketMin as number)}`);
          out.push(
            `M ${x(new Date(run[0].measured_at).getTime())} ${y(run[0].bucketMax as number)} ${top
              .slice(1)
              .join(" ")} ${bottom.join(" ")} Z`,
          );
        }
        run = [];
      };
      let prevT: number | null = null;
      for (const m of pts) {
        if (m.bucketMin == null || m.bucketMax == null) {
          flush();
          prevT = null;
          continue;
        }
        const t = new Date(m.measured_at).getTime();
        if (prevT != null && t - prevT > gapThreshold) flush();
        run.push(m);
        prevT = t;
      }
      flush();
      return out;
    };
    // Soft area fill under the primary line, one polygon PER CONTIGUOUS RUN — split on the
    // same [gapThreshold] the line above breaks on: a single first-to-last polygon drew a
    // ribbon straight across a gap the line itself already breaks (e.g. an unlogged nutrition
    // day). Twin: Android `MeasurementChart`'s area-fill loop in `PersonScreen.kt`.
    const areaPaths = (): string[] => {
      const vp = pts.filter((m) => m.value != null);
      if (vp.length < 2) return [];
      const baseY = H - PAD.bottom;
      const out: string[] = [];
      let run: typeof vp = [];
      const flush = () => {
        if (run.length >= 2) {
          const xx = (m: (typeof run)[number]) => x(new Date(m.measured_at).getTime());
          let d = `M ${xx(run[0])} ${baseY}`;
          for (const m of run) d += ` L ${xx(m)} ${y(m.value as number)}`;
          d += ` L ${xx(run[run.length - 1])} ${baseY} Z`;
          out.push(d);
        }
        run = [];
      };
      let prevT: number | null = null;
      for (const m of vp) {
        const t = new Date(m.measured_at).getTime();
        if (prevT != null && t - prevT > gapThreshold) flush();
        run.push(m);
        prevT = t;
      }
      flush();
      return out;
    };
    // Trailing 7-day moving average over the value points (smooths day-to-day noise).
    const trend = () => {
      const vp = pts
        .filter((m) => m.value != null)
        .map((m) => ({ t: new Date(m.measured_at).getTime(), v: m.value as number }));
      if (vp.length < 3) return "";
      const WINDOW = 7 * DAY;
      const out: string[] = [];
      for (let i = 0; i < vp.length; i++) {
        let sum = 0;
        let c = 0;
        for (let j = i; j >= 0 && vp[j].t >= vp[i].t - WINDOW; j--) {
          sum += vp[j].v;
          c += 1;
        }
        out.push(`${i === 0 ? "M" : "L"} ${x(vp[i].t)} ${y(sum / c)}`);
      }
      return out.join(" ");
    };
    // `extent` is the unfitted scale — what the text alternative states, fitted or not, so the
    // focused view never misreports where the readings lie.
    return {
      pts,
      x,
      y,
      yc,
      min,
      max,
      extent: full,
      paired,
      line,
      trend,
      bandPaths,
      areaPaths,
      tMin,
      tMax,
      labelMin,
      labelMax,
      plotW,
      ticks,
      tickLabels,
      padLeft,
      canFit,
      fitOn,
      offAbove,
      offBelow,
      ranged,
      gapThreshold,
    };
  }, [sorted, view, W, band, band2, target, cumulative, minSpan, formatAxisTick, yDomain, grain, fit, breakGapMs, formatContext, pointRanges]);

  // Which points get a marker. Every reading of a discrete or sparse series: there the markers ARE
  // the data. Otherwise the latest (the editorial look; hover still works via the crosshair), and
  // a reading with a gap on both sides: no line reaches it, so without a marker it is not drawn at
  // all. A paired series (BP) is TWO series, and the diastolic points need their own.
  const markedPoints = (key: "value" | "value2"): BucketPoint[] => {
    const ps = (chart?.pts ?? []).filter((m) => m[key] != null);
    if (!chart || markEvery) return ps;
    const marked = new Set(isolatedPoints(ps.map((m) => new Date(m.measured_at).getTime()), chart.gapThreshold));
    if (key === "value") marked.add(ps.length - 1);
    return ps.filter((_, i) => marked.has(i));
  };

  const readingLabel = (m: BucketPoint) => formatValue
    ? `${formatValue(m.value)}${!formatValueIncludesUnit && m.unit ? ` ${m.unit}` : ""}`
    : formatReading(m);
  // A band or target shown as text prints like a reading (formatBand's rule).
  const captionValue = (v: number) => formatValue ? formatValue(v) : formatReadingValue(v);

  const fmtDate = (t: number) => formatDate(t, { month: "short", day: "numeric" });
  const unit = sorted.length ? sorted[0].unit ?? metricUnit(sorted[0].metric_type) : "";
  const captionUnit = formatValue && formatValueIncludesUnit ? null : unit;
  // Series display name for the aria-label + legend: a custom metric ("other") is
  // labelled with its own name (humanised — connectors write machine keys like
  // "resting_heart_rate"), not the generic "Other".
  const seriesLabel =
    seriesLabelProp ??
    (sorted.length
      ? sorted[0].metric_type === "other" && sorted[0].custom_metric
        ? customMetricLabel(sorted[0].custom_metric)
        : metricLabel(sorted[0].metric_type)
      : "");
  const spanDays = (view.winMax - view.winMin) / DAY;
  // For sub-year spans show the day; for long spans show month/year on axis ends.
  const fmtAxis = (t: number) =>
    spanDays > 200 ? formatDate(t, { month: "short", year: "2-digit" }) : fmtDate(t);
  // The raw payload handed in is a max_points-decimated SAMPLE of a denser window: the caller's
  // true count exceeds the points it passed. Compared with the PAYLOAD, not the points
  // the window shows — a 14D window anchored on the newest reading can leave one reading of an
  // undecimated fetch outside it. A cumulative chart's points are day totals, never a sample.
  // Twin: android/iOS `sampledReadingCount`.
  const decimated =
    grain === "raw" && !cumulative && typeof readingCount === "number" && readingCount > sorted.length;
  // A decimated payload's off-axis count is of plotted points, not readings.
  const offAxisNoun = decimated ? "point" : "reading";

  /**
   * The chart's text alternative.
   *
   * "Steps over time" told a screen-reader user only that a chart existed — the visual
   * carries a period, an extent and a direction of travel, none of which was available in
   * text. The sentence now says what the picture shows.
   */
  const chartDescription = useMemo(() => {
    const base = `${seriesLabel} over time${grain === "raw" ? "" : ` — ${grainLabel(grain)}`}`;
    if (!chart || chart.pts.length === 0) return `${base}. No readings in this range.`;
    const fmt = (v: number) => (formatValue ? formatValue(v) : String(Math.round(v * 10) / 10));
    const u = unit && !(formatValue && formatValueIncludesUnit) ? ` ${unit}` : "";
    const vals = chart.pts.map((m) => m.value).filter((v): v is number => v != null);
    const [lo, hi] = chart.extent;
    // Newer half vs older half — the same comparison the visible trend pill makes, and like the
    // pill (and the Android/iOS trend caption) only from SPARSE_READINGS points: below that no
    // direction is spoken at all, not even "steady".
    let dir: string | null = null;
    if (spokenTrend && vals.length >= SPARSE_READINGS) {
      dir = "steady";
      const mid = Math.floor(vals.length / 2);
      const mean = (a: number[]) => a.reduce((x, y) => x + y, 0) / a.length;
      const older = mean(vals.slice(0, mid));
      const newer = mean(vals.slice(mid));
      // Movement under 2% of the plotted extent is noise, not a trend.
      const span = Math.max(1e-9, hi - lo);
      if (Math.abs(newer - older) / span >= 0.02)
        dir = newer > older ? "trending up" : "trending down";
    }
    // Report the TRUE reading count when the payload is a decimated sample of a denser window
    // — "3948 readings (showing 1000)" rather than a bare, misleading "1000 points".
    const countPhrase = decimated
      ? `${readingCount} readings (showing ${chart.pts.length})`
      : `${chart.pts.length} point${chart.pts.length === 1 ? "" : "s"}`;
    return (
      `${base}. ${countPhrase}${chart.paired ? ", systolic and diastolic" : ""}, ` +
      `${formatDate(chart.labelMin)} to ${formatDate(chart.labelMax)}, ` +
      `${fmt(lo)}${u} to ${fmt(hi)}${u}${dir ? `, ${dir}` : ""}.` +
      (formatValue ? ` Values ${fmt(Math.min(...vals))}${u} to ${fmt(Math.max(...vals))}${u}.` : "") +
      // A fitted axis leaves readings off it — the same sentence the visible caption says.
      (chart.fitOn ? ` ${offAxisCaption(chart.offAbove, chart.offBelow, offAxisNoun)}.` : "") +
      // The whiskers are aria-hidden marks, so the sentence is what tells a screen reader.
      (chart.ranged.length > 0 ? ` ${PER_POINT_RANGES_SPOKEN}` : "") +
      (dayBars && chart.pts.length <= SPOKEN_DAY_BARS
        ? ` ${chart.pts.map((m) => `${formatDate(m.measured_at)}: ${readingLabel(m)}${target != null && dayBars.onTarget(m.value) ? ", on target" : ""}`).join(", ")}.`
        : "")
    );
  }, [seriesLabel, grain, chart, formatValue, formatValueIncludesUnit, unit, readingCount, decimated, offAxisNoun, formatContext, spokenTrend, dayBars, target]);

  // The pad the active scale used — the drag maths must agree with it or a zoom selection
  // maps to the wrong times.
  const padLeft = chart?.padLeft ?? PAD.left;
  const clientToPlotX = (clientX: number) => {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect || !rect.width) return padLeft;
    const px = ((clientX - rect.left) / rect.width) * W;
    return Math.max(padLeft, Math.min(W - PAD.right, px));
  };

  const onMove = (e: ReactMouseEvent<SVGSVGElement>) => {
    if (!chart) return;
    if (drag) {
      setDrag({ x0: drag.x0, x1: clientToPlotX(e.clientX) });
      return;
    }
    const px = ((e.clientX - (svgRef.current?.getBoundingClientRect().left ?? 0)) /
      (svgRef.current?.getBoundingClientRect().width || 1)) * W;
    let best = 0;
    let bestDist = Infinity;
    chart.pts.forEach((m, i) => {
      const dist = Math.abs(chart.x(new Date(m.measured_at).getTime()) - px);
      if (dist < bestDist) {
        bestDist = dist;
        best = i;
      }
    });
    setHover(best);
  };

  const onDown = (e: ReactMouseEvent<SVGSVGElement>) => {
    if (!chart) return;
    setHover(null);
    setDrag({ x0: clientToPlotX(e.clientX), x1: clientToPlotX(e.clientX) });
  };
  const onUp = (e: ReactMouseEvent<SVGSVGElement>) => {
    if (!drag) return;
    const x1 = clientToPlotX(e.clientX);
    const dist = Math.abs(x1 - drag.x0);
    setDrag(null);
    if (dist < 6 || !chart) return; // a click, not a drag — ignore
    // Convert the two plot-x edges to times via the active scale.
    const a = chart.tMin + ((drag.x0 - chart.padLeft) / chart.plotW) * (chart.tMax - chart.tMin);
    const b = chart.tMin + ((x1 - chart.padLeft) / chart.plotW) * (chart.tMax - chart.tMin);
    setZoom([Math.min(a, b), Math.max(a, b)]);
  };

  const zoomed = zoom != null;
  // Each day of about a week, as long as the names fit side by side.
  const weekNames = dayBars && chart ? weekOfDayNames(view.winMin, view.winMax, effectiveTimeZone()) : [];
  const dayNames = chart && weekNames.every((d) => d.name.length * 6.2 + 4 <= chart.plotW / weekNames.length) ? weekNames : [];
  // A fitted axis leaves readings past its ends, and nothing in an SVG clips by default: the line
  // to a 260 kg typo would paint over the header. Clip the series to the plot VERTICALLY only (an
  // x clip would half-cut the first and last markers, which sit on the plot edges) — and only
  // while fitted, so the unfitted output is exactly what it was.
  const clipToPlot = (node: ReactNode) =>
    chart?.fitOn ? (
      <>
        <defs>
          <clipPath id={clipId}>
            <rect x={0} y={PAD.top} width={W} height={H - PAD.top - PAD.bottom} />
          </clipPath>
        </defs>
        <g clipPath={`url(#${clipId})`}>{node}</g>
      </>
    ) : (
      node
    );

  return (
    <div ref={wrapRef} className="w-full">
      {/* time-range controls: the shared selector (presets + custom range) when the chart
          owns its window; hidden when a parent owns it (showControls=false or a `range`
          prop). Drag-to-zoom + "Reset zoom" stay available regardless, and so does the
          "Focus on usual readings" toggle whenever an extreme reading squashes the axis. */}
      {((showControls && !range) || zoomed || chart?.canFit) && (
      <div className="mb-2 flex flex-wrap items-center gap-2">
        {showControls && !range && (
          <TimeRangeChips value={sel} onChange={(v) => { setZoom(null); setSel(v); }} />
        )}
        {zoomed && (
          <button
            type="button"
            onClick={() => setZoom(null)}
            className="min-h-11 rounded-md border px-3 py-1 text-xs text-muted-foreground hover:text-foreground"
          >
            Reset zoom
          </button>
        )}
        {chart?.canFit && (
          <button
            type="button"
            aria-pressed={fit}
            onClick={() => setFit((v) => !v)}
            className="min-h-11 rounded-md border px-3 py-1 text-xs text-muted-foreground hover:text-foreground aria-pressed:bg-muted aria-pressed:text-foreground print:hidden"
          >
            Focus on usual readings
          </button>
        )}
      </div>
      )}

      {!chart ? (
        <p className="py-10 text-center text-sm text-muted-foreground">
          No readings in this range.
        </p>
      ) : (
        <svg
          ref={svgRef}
          viewBox={`0 0 ${W} ${H}`}
          width="100%"
          height={H}
          role="img"
          aria-label={chartDescription}
          className={cn(drag ? "cursor-col-resize" : "cursor-crosshair", "select-none")}
          onMouseMove={onMove}
          onMouseLeave={() => {
            setHover(null);
            setDrag(null);
          }}
          onMouseDown={onDown}
          onMouseUp={onUp}
          onDoubleClick={() => setZoom(null)}
        >
          {/* activity spans (e.g. workouts) shaded behind everything */}
          {activityRanges?.map((r, i) => {
            const x0 = chart.x(Math.max(r.start, view.winMin));
            const x1 = chart.x(Math.min(r.end, view.winMax));
            if (r.end < view.winMin || r.start > view.winMax || x1 <= x0) return null;
            return (
              <rect
                key={`act-${i}`}
                x={x0}
                width={Math.max(1, x1 - x0)}
                y={PAD.top}
                height={H - PAD.top - PAD.bottom}
                className="fill-amber-400/15"
              >
                <title>Activity</title>
              </rect>
            );
          })}
          {/* Interpretive score bands (behind everything). Each carries a <title> so the
              region is nameable, and the band labels are also printed in the legend — the
              tint is never the only way to read which band a score falls in. */}
          {scoreBands?.map((b) => {
            const top = chart.y(Math.min(b.max, chart.max));
            const bottom = chart.y(Math.max(b.min, chart.min));
            const height = Math.max(0, bottom - top);
            if (height <= 0) return null;
            return (
              <rect
                key={`score-band-${b.min}-${b.max}`}
                x={chart.padLeft}
                width={W - chart.padLeft - PAD.right}
                y={top}
                height={height}
                className={severityBandFill(b.severity)}
              >
                <title>{`${b.min}–${b.max}: ${b.label}`}</title>
              </rect>
            );
          })}
          {/* shaded "normal" band(s) (behind everything). A paired metric gets one per
              series — a single band shaded across both is what made every normal diastolic
              read as out-of-range. */}
          {band && (
            <rect
              x={chart.padLeft}
              width={W - chart.padLeft - PAD.right}
              y={chart.y(band.high)}
              height={Math.max(0, chart.y(band.low) - chart.y(band.high))}
              className="fill-success/10"
            />
          )}
          {band2 && chart.paired && (
            <rect
              x={chart.padLeft}
              width={W - chart.padLeft - PAD.right}
              y={chart.y(band2.high)}
              height={Math.max(0, chart.y(band2.low) - chart.y(band2.high))}
              className="fill-success/10"
            />
          )}
          {/* target line (dashed) */}
          {typeof target === "number" && !dayBars && (
            <line
              x1={chart.padLeft}
              x2={W - PAD.right}
              y1={chart.y(target)}
              y2={chart.y(target)}
              className="stroke-success/70"
              strokeWidth={1.5}
              strokeDasharray="4 3"
            />
          )}
          {chart.ticks.map((v, i) => (
            <g key={v}>
              <line
                x1={chart.padLeft}
                x2={W - PAD.right}
                y1={chart.y(v)}
                y2={chart.y(v)}
                className="stroke-border"
                strokeWidth={1}
              />
              <text
                x={chart.padLeft - 6}
                y={chart.y(v) + 3}
                textAnchor="end"
                className="fill-muted-foreground text-[10px] tabular-nums"
              >
                {chart.tickLabels[i]}
              </text>
            </g>
          ))}
          {/* Timeline annotations — vertical markers, CLUSTERED by pixel proximity so hundreds
              of notes don't become an unreadable wall of lines. A cluster shows one marker with
              a count; the tooltip lists the notes in it. */}
          {(() => {
            const inWin = (annotations ?? [])
              .map((a) => ({ ...a, t: new Date(a.at).getTime() }))
              .filter((a) => a.t >= view.winMin && a.t <= view.winMax)
              .sort((p, q) => p.t - q.t);
            const clusters: { x: number; items: typeof inWin }[] = [];
            for (const a of inWin) {
              const ax = chart.x(a.t);
              const last = clusters[clusters.length - 1];
              if (last && Math.abs(ax - last.x) < 10) last.items.push(a);
              else clusters.push({ x: ax, items: [a] });
            }
            const axisY = H - PAD.bottom;
            const noteLines = (c: (typeof clusters)[number]): string[] =>
              c.items.length === 1
                ? [`${formatDate(c.items[0].t, { month: "short", day: "numeric" })} · ${c.items[0].note}`]
                : [
                    `${c.items.length} notes:`,
                    ...c.items
                      .slice(0, 6)
                      .map((it) => `• ${formatDate(it.t, { month: "short", day: "numeric" })} ${it.note}`),
                    ...(c.items.length > 6 ? [`…+${c.items.length - 6} more`] : []),
                  ];
            const markers = clusters.map((c, i) => {
              const single = c.items.length === 1;
              return (
                // Easy to spot but out of the way: a faint full-height guide aligns the marker to
                // the data; a small flag pinned to the x-axis carries the note. The whole vertical
                // strip is a hover/tap target, so pointing anywhere on the guide reveals the text.
                <g
                  key={i}
                  className="cursor-pointer"
                  onMouseEnter={() => setHoverNote(i)}
                  onMouseLeave={() => setHoverNote((h) => (h === i ? null : h))}
                >
                  <title>{noteLines(c).join("\n")}</title>
                  <line
                    x1={c.x}
                    x2={c.x}
                    y1={PAD.top}
                    y2={axisY}
                    className={hoverNote === i ? "stroke-primary/40" : "stroke-primary/15"}
                    strokeWidth={1}
                    strokeDasharray="2 3"
                  />
                  {/* invisible full-height hit target so the marker is easy to hover/tap */}
                  <rect x={c.x - 7} y={PAD.top} width={14} height={axisY - PAD.top} fill="transparent" />
                  <path
                    d={`M ${c.x} ${axisY - 9} L ${c.x - 5} ${axisY} L ${c.x + 5} ${axisY} Z`}
                    className="fill-primary"
                  />
                  {!single && (
                    <text
                      x={c.x}
                      y={axisY - 12}
                      textAnchor="middle"
                      className="fill-primary text-[9px] font-semibold"
                    >
                      {c.items.length}
                    </text>
                  )}
                </g>
              );
            });
            const hc = hoverNote != null ? clusters[hoverNote] : null;
            let tip = null;
            if (hc) {
              const lines = noteLines(hc);
              const boxW = 210;
              const flip = hc.x + 12 + boxW > W - PAD.right;
              const tx = flip ? hc.x - 12 - boxW : hc.x + 12;
              tip = (
                <foreignObject
                  x={Math.max(4, tx)}
                  y={PAD.top}
                  width={boxW}
                  height={Math.min(160, 22 + lines.length * 18)}
                  pointerEvents="none"
                >
                  <div className="rounded-md border border-border bg-popover px-2.5 py-1.5 text-[11px] leading-snug text-popover-foreground shadow-md">
                    {lines.map((l, j) => (
                      <p key={j} className={j === 0 && lines.length > 1 ? "font-semibold" : ""}>
                        {l}
                      </p>
                    ))}
                  </div>
                </foreignObject>
              );
            }
            return (
              <>
                {markers}
                {tip}
              </>
            );
          })()}
          {(yLabel ?? unit) && (
            <text
              x={11}
              y={PAD.top + (H - PAD.top - PAD.bottom) / 2}
              textAnchor="middle"
              transform={`rotate(-90 11 ${PAD.top + (H - PAD.top - PAD.bottom) / 2})`}
              className="fill-muted-foreground text-[10px] font-medium"
            >
              {yLabel ?? unit}
            </text>
          )}
          {/* X-axis date ticks (range ends), then the centred axis title below them. A padded
              sparse window's labels sit at the dates they name, inside the pad (as on Android/iOS). */}
          {dayNames.map((d) => (
            <text key={d.noon} x={chart.x(d.noon)} y={H - PAD.bottom + 16} textAnchor="middle" className="fill-muted-foreground text-[10px]">
              {d.name}
            </text>
          ))}
          {dayNames.length === 0 && <><text
            x={view.labelMin != null ? chart.x(chart.labelMin) : chart.padLeft}
            y={H - PAD.bottom + 16}
            textAnchor="start"
            className="fill-muted-foreground text-[10px]"
          >
            {fmtAxis(chart.labelMin)}
          </text>
          <text
            x={view.labelMax != null ? chart.x(chart.labelMax) : W - PAD.right}
            y={H - PAD.bottom + 16}
            textAnchor="end"
            className="fill-muted-foreground text-[10px]"
          >
            {fmtAxis(chart.labelMax)}
          </text></>}
          <text
            x={chart.padLeft + (W - chart.padLeft - PAD.right) / 2}
            y={H - 6}
            textAnchor="middle"
            className="fill-muted-foreground text-[10px] font-medium"
          >
            {xLabel}
          </text>
          {cumulative && cumulativeBars ? (
            // Daily-total bars from a zero baseline.
            (() => {
              const base = chart.y(Math.max(0, chart.min));
              // Bar width: ~70% of a day, clamped so sparse data isn't a sliver / huge.
              const bw = Math.max(2, Math.min(28, (chart.plotW / Math.max(1, spanDays)) * 0.7));
              const bars = chart.pts.map((m) => {
                const cx = chart.x(new Date(m.measured_at).getTime());
                const top = chart.y(m.value);
                const met = dayBars?.onTarget(m.value);
                return (
                  <rect
                    key={m.id}
                    x={cx - bw / 2}
                    y={Math.min(top, base)}
                    width={bw}
                    height={Math.max(1, Math.abs(base - top))}
                    rx={2}
                    className={dayBars ? DAY_BAR_FILL[dayBars.tone][met ? "met" : "missed"] : "fill-primary"}
                  >
                    <title>{`${readingLabel(m)} · ${formatDate(m.measured_at)}${typeof target === "number" && met ? " · on target" : ""}`}</title>
                  </rect>
                );
              });
              if (!dayBars || typeof target !== "number") return bars;
              // Over the bars, which would otherwise hide it, in a tone neither kind of bar has.
              return (
                <>
                  {bars}
                  <line
                    x1={chart.padLeft}
                    x2={W - PAD.right}
                    y1={chart.y(target)}
                    y2={chart.y(target)}
                    className="stroke-ochre"
                    strokeWidth={1.5}
                    strokeDasharray="6 4"
                  />
                </>
              );
            })()
          ) : (
            clipToPlot(
            <>
              {/* Bucket min–max band — the excursions a mean line would hide. Decorative here
                  (the aria-label + legend below already state it), so aria-hidden. */}
              {chart.bandPaths().map((d, i) => (
                <path key={`band-${i}`} d={d} className="fill-primary/20 stroke-none" aria-hidden />
              ))}
              {/* Each reading's own range: a stem low→high with a 6px cap at each bound (a
                  one-sided range draws only its cap), in the band's tone, behind the reading.
                  Decorative — the text alternative carries PER_POINT_RANGES_SPOKEN. */}
              {chart.ranged.map((r) => {
                const cx = chart.x(r.t);
                const cap = (v: number) => (
                  <line x1={cx - 3} x2={cx + 3} y1={chart.y(v)} y2={chart.y(v)} />
                );
                return (
                  <g key={`range-${r.id}`} data-testid="point-range" aria-hidden className="stroke-success/60" strokeWidth={1.5}>
                    {r.low != null && r.high != null && (
                      <line x1={cx} x2={cx} y1={chart.y(r.high)} y2={chart.y(r.low)} />
                    )}
                    {r.low != null && cap(r.low)}
                    {r.high != null && cap(r.high)}
                  </g>
                );
              })}
              {chart.paired && (
                <path
                  d={chart.line("value2")}
                  fill="none"
                  className="stroke-muted-foreground"
                  strokeWidth={2}
                />
              )}
              {/* Soft area fill under the primary line — the design's editorial chart.
                  Suppressed for a `discrete` series: an area between two point-in-time
                  events implies a continuum between them that does not exist. Drawn PER RUN
                  (chart.areaPaths) so a gap the line itself breaks isn't bridged by the fill. */}
              {!discrete &&
                chart.areaPaths().map((d, i) => (
                  <path key={`area-${i}`} d={d} className="fill-primary/[0.08] stroke-none" />
                ))}
              <path
                d={chart.line("value")}
                fill="none"
                className="stroke-primary"
                // A discrete series gets a thin connector: it shows order, not a trajectory.
                strokeWidth={discrete ? 1 : 2}
                strokeLinejoin="round"
              />
              {markedPoints("value").map((m) => (
                <circle
                  key={m.id}
                  cx={chart.x(new Date(m.measured_at).getTime())}
                  cy={chart.y(m.value as number)}
                  r={3.5}
                  className="fill-primary stroke-card"
                  strokeWidth={1.5}
                >
                  <title>{`${readingLabel(m)} · ${formatDate(m.measured_at)}`}</title>
                </circle>
              ))}
              {chart.paired && markedPoints("value2").map((m) => (
                <circle
                  key={`${m.id}-v2`}
                  cx={chart.x(new Date(m.measured_at).getTime())}
                  cy={chart.y(m.value2 as number)}
                  r={3.5}
                  className="fill-muted-foreground stroke-card"
                  strokeWidth={1.5}
                >
                  <title>{`${readingLabel(m)} · ${formatDate(m.measured_at)}`}</title>
                </circle>
              ))}
              {trendLine && (
                <path
                  d={chart.trend()}
                  fill="none"
                  className="stroke-amber-500"
                  strokeWidth={2}
                  strokeDasharray="5 3"
                  strokeLinejoin="round"
                  opacity={0.9}
                />
              )}
            </>,
            )
          )}
          {/* On a fitted axis every value left off it gets a small triangle on the edge it went
              past — above points up, below points down — titled with its TRUE value, so the
              focused chart never silently drops a reading. Drawn outside the clip. */}
          {chart.fitOn &&
            chart.pts.flatMap((m) => {
              const cx = chart.x(new Date(m.measured_at).getTime());
              const label = `${readingLabel(m)} · ${formatDate(m.measured_at)}`;
              const edge = (v: number | null | undefined, key: string, fill: string) =>
                v != null && (v > chart.max || v < chart.min)
                  ? [
                      <path
                        key={key}
                        d={
                          v > chart.max
                            ? `M ${cx} ${PAD.top} l -4 7 l 8 0 Z`
                            : `M ${cx} ${H - PAD.bottom} l -4 -7 l 8 0 Z`
                        }
                        className={fill}
                      >
                        <title>{`${label} — ${v > chart.max ? "above" : "below"} the axis`}</title>
                      </path>,
                    ]
                  : [];
              return [
                ...edge(m.value, `edge-${m.id}`, "fill-primary"),
                ...(chart.paired ? edge(m.value2, `edge-${m.id}-v2`, "fill-muted-foreground") : []),
              ];
            })}
          {/* drag-to-zoom selection band */}
          {drag && Math.abs(drag.x1 - drag.x0) > 2 && (
            <rect
              x={Math.min(drag.x0, drag.x1)}
              y={PAD.top}
              width={Math.abs(drag.x1 - drag.x0)}
              height={H - PAD.top - PAD.bottom}
              className="fill-primary/15 stroke-primary/40"
              strokeWidth={1}
              pointerEvents="none"
            />
          )}
          {hover != null &&
            !drag &&
            chart.pts[hover] &&
            (() => {
              const m = chart.pts[hover];
              const hx = chart.x(new Date(m.measured_at).getTime());
              const valueLabel = readingLabel(m);
              // Date AND time in the user's format; a whole-day point has no time to show.
              const dateLabel = dateOnly || cumulative ? formatDate(m.measured_at) : formatDateTime(m.measured_at);
              // A bucket also names its exact extremes — the mean alone would hide them.
              const rangeLabel =
                m.bucketMin != null && m.bucketMax != null
                  ? `${grainAdjective(grain)} range ${Math.round(m.bucketMin * 10) / 10}–${
                      Math.round(m.bucketMax * 10) / 10
                    }${unit ? ` ${unit}` : ""}`
                  : null;
              const boxW =
                Math.max(valueLabel.length, dateLabel.length, rangeLabel?.length ?? 0) * 6.3 + 16;
              const boxH = rangeLabel ? 46 : 34;
              const flip = hx + 10 + boxW > W - PAD.right;
              const bx = Math.max(4, Math.min(W - boxW - 4, flip ? hx - 10 - boxW : hx + 10));
              return (
                <g pointerEvents="none">
                  <line
                    x1={hx}
                    x2={hx}
                    y1={PAD.top}
                    y2={H - PAD.bottom}
                    className="stroke-muted-foreground"
                    strokeWidth={1}
                    strokeDasharray="3 3"
                  />
                  <circle
                    cx={hx}
                    cy={chart.yc(m.value)}
                    r={4}
                    className="fill-primary stroke-background"
                    strokeWidth={1.5}
                  />
                  {chart.paired && m.value2 != null && (
                    <circle
                      cx={hx}
                      cy={chart.yc(m.value2)}
                      r={4}
                      className="fill-muted-foreground stroke-background"
                      strokeWidth={1.5}
                    />
                  )}
                  <rect
                    x={bx}
                    y={PAD.top + 4}
                    width={boxW}
                    height={boxH}
                    rx={4}
                    className="fill-card stroke-border"
                    strokeWidth={1}
                  />
                  <text x={bx + 8} y={PAD.top + 19} className="fill-foreground text-[11px] font-medium">
                    {valueLabel}
                  </text>
                  <text x={bx + 8} y={PAD.top + 31} className="fill-muted-foreground text-[10px]">
                    {dateLabel}
                  </text>
                  {rangeLabel && (
                    <text x={bx + 8} y={PAD.top + 43} className="fill-muted-foreground text-[10px]">
                      {rangeLabel}
                    </text>
                  )}
                </g>
              );
            })()}
        </svg>
      )}
      {/* Regimen lane strip — a SIBLING of the plot svg, sharing its x scale (both are 1:1
          with the measured width W). Its own role="img" carries the only text alternative
          screen readers will announce; marks inside a role="img" are silent by design. */}
      {chart &&
        regimenLanes &&
        regimenLanes.length > 0 &&
        (() => {
          const laneTotal = LANE_GAP + regimenLanes.length * LANE_H;
          const spanDays = (view.winMax - view.winMin) / DAY;
          const detail = laneDetailFor(spanDays);
          const dayW = Math.max(1, chart.x(view.winMin + DAY) - chart.x(view.winMin) - 1);
          return (
            <svg
              viewBox={`0 0 ${W} ${laneTotal}`}
              width="100%"
              height={laneTotal}
              role="img"
              aria-label={laneAriaLabel(regimenLanes)}
              className="select-none"
            >
              {lanesInView(regimenLanes, view.winMin, view.winMax).map((lane, i) => {
                const barY = LANE_GAP + i * LANE_H + 7;
                return (
                  <g key={lane.id}>
                    {/* active-period bar(s) */}
                    {lane.spans.map((sp, j) => {
                      const end = sp.end ?? view.winMax;
                      if (end < view.winMin || sp.start > view.winMax) return null;
                      const x0 = chart.x(Math.max(sp.start, view.winMin));
                      const x1 = chart.x(Math.min(end, view.winMax));
                      if (x1 <= x0) return null;
                      return (
                        <rect
                          key={`sp-${j}`}
                          x={x0}
                          width={Math.max(1, x1 - x0)}
                          y={barY}
                          height={8}
                          rx={4}
                          className={lane.approximate ? "fill-primary/25" : "fill-primary/45"}
                        />
                      );
                    })}
                    {/* per-day adherence cells; suppressed past DOT_MAX_DAYS where a cell
                        would be sub-pixel and would read as precision it does not have */}
                    {detail === "dots" &&
                      lane.days
                        ?.filter((d) => d.day >= view.winMin && d.day <= view.winMax)
                        .map((d) =>
                          d.level === "off" ? null : (
                            <rect
                              key={`d-${d.day}`}
                              x={chart.x(d.day) - dayW / 2}
                              width={dayW}
                              y={barY}
                              height={8}
                              className={
                                d.level === "full" ? "fill-success/80" : "fill-destructive/60"
                              }
                            />
                          ),
                        )}
                    {/* start / stop / change / dose marks */}
                    {lane.marks
                      .filter((m) => m.at >= view.winMin && m.at <= view.winMax)
                      .map((m, k) => (
                        <path
                          key={`m-${k}`}
                          d={`M ${chart.x(m.at)} ${barY - 3} l -3 -5 l 6 0 Z`}
                          className="fill-foreground/70"
                        />
                      ))}
                  </g>
                );
              })}
            </svg>
          );
        })()}
      {chart && sorted.length > 0 && !dayBars && (
        <p className="mt-1 text-[10px] text-muted-foreground">
          Latest {cumulative ? "daily total " : grain === "raw" ? "" : `${grainAdjective(grain)} mean `}
          {readingLabel(sorted[sorted.length - 1])}{" "}
          ·{" "}
          {formatDate(sorted[sorted.length - 1].measured_at, dateOpts)}
        </p>
      )}
      {chart?.fitOn && (
        <p className="mt-1 text-[10px] text-muted-foreground">
          {offAxisCaption(chart.offAbove, chart.offBelow, offAxisNoun)}
        </p>
      )}
      {chart && !dayBars && (
        <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] text-muted-foreground">
          {/* The lane strip is a role="img" svg, so its inner marks are silent to screen
              readers AND unlabelled visually — this legend is what names each lane. */}
          {regimenLanes?.map((lane) => (
            <span key={lane.id} className="flex items-center gap-1">
              <span
                className={cn(
                  "inline-block h-2 w-3 rounded-sm",
                  lane.approximate ? "bg-primary/25" : "bg-primary/45",
                )}
              />
              {lane.label}
              {lane.approximate ? " (approx.)" : ""}
            </span>
          ))}
          {band && (
            <span className="flex items-center gap-1">
              <span className="inline-block h-2 w-3 rounded-sm bg-success/20" />
              {/* On a paired chart the legend has to say WHICH series each band is for —
                  "your range 90–120" beside a diastolic line reads as a verdict on it. */}
              {chart.paired && band2 ? `${refLabel} (systolic)` : refLabel}{" "}
              {captionValue(band.low)}–{captionValue(band.high)}
              {captionUnit ? ` ${captionUnit}` : ""}
            </span>
          )}
          {band2 && chart.paired && (
            <span className="flex items-center gap-1">
              <span className="inline-block h-2 w-3 rounded-sm bg-success/20" />
              {refLabel} (diastolic) {captionValue(band2.low)}–
              {captionValue(band2.high)}
              {captionUnit ? ` ${captionUnit}` : ""}
            </span>
          )}
          {typeof target === "number" && (
            <span className="flex items-center gap-1">
              <span className="inline-block h-0 w-3 border-t border-dashed border-success/70" />
              target {captionValue(target)}
              {captionUnit ? ` ${captionUnit}` : ""}
            </span>
          )}
          {/* Per-series swatch label(s): paired BP shows Systolic + Diastolic; a bar metric
              shows a filled chip; otherwise the single line is labelled with the metric. */}
          {cumulative && cumulativeBars ? (
            <span className="flex items-center gap-1">
              <span className="inline-block size-2 rounded-sm bg-primary" />
              {seriesLabel}
            </span>
          ) : chart.paired ? (
            <>
              <span className="flex items-center gap-1">
                <span className="inline-block h-0.5 w-3 bg-primary" />
                Systolic{grain === "raw" ? "" : ` (${grainAdjective(grain)} mean)`}
              </span>
              <span className="flex items-center gap-1">
                <span className="inline-block h-0.5 w-3 bg-muted-foreground" />
                Diastolic{grain === "raw" ? "" : ` (${grainAdjective(grain)} mean)`}
              </span>
            </>
          ) : (
            <span className="flex items-center gap-1">
              <span className="inline-block h-0.5 w-3 bg-primary" />
              {grain === "raw" ? seriesLabel : `${seriesLabel} · ${grainAdjective(grain)} mean`}
            </span>
          )}
          {/* The band is exact, so name it — "shaded daily range", not a confidence interval. */}
          {grain !== "raw" && !cumulative && (
            <span className="flex items-center gap-1">
              <span className="inline-block h-2 w-3 rounded-sm bg-primary/20" />
              {grainAdjective(grain)} range (min–max)
            </span>
          )}
          <span>
            {/* True count when the raw payload is a decimated sample of a denser window. */}
            {decimated ? (
              <>n = {readingCount} (showing {chart.pts.length})</>
            ) : (
              <>
                n = {chart.pts.length}
                {grain === "raw" ? "" : ` ${grainNoun(grain)}${chart.pts.length === 1 ? "" : "s"}`}
              </>
            )}
          </span>
        </p>
      )}
    </div>
  );
}
