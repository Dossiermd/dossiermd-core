package com.dossiermd.ui

import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.RollupCoverage
import com.dossiermd.data.SeriesSummaryOut
import java.time.LocalDate
import java.time.temporal.ChronoUnit

/**
 * Grain routing for measurement series — WHERE a call site gets its points from.
 *
 * Routing is a property of the CALL SITE, not of the window. Three classes:
 *  - RAW   — always raw readings, at any window. These CANNOT be derived from any aggregate:
 *            time-in-range (it integrates BETWEEN consecutive readings), distribution histograms,
 *            median/IQR/percentiles, time-of-day patterns, HR zones, per-reading identity
 *            (edit/delete), per-reading provenance/notes/unit, and blood pressure pairing a
 *            systolic with ITS OWN diastolic.
 *  - DAY   — always `grain="day"`, at any window. These already fold to one value per day before
 *            doing anything (readiness/resilience, episode day-correlations, calorie day totals),
 *            so the bucket mean IS their input, exactly.
 *  - CHART — the plain metric line chart: pick the grain from the visible span so it gets roughly
 *            one point per pixel ([grainForSpan]), never more work than it needs.
 *
 * Two rules ride along with a bucketed series: the chart MUST draw the bucket's exact min–max band
 * and be labelled as aggregated ([grainLabel]) — a bare mean line hides every excursion — and any
 * statistic comes from the server's complete summary, never from bucket means (see
 * [MetricAnalyticsPanel]).
 *
 * TWINS — keep the thresholds, the coverage gate and the bucket→point mapping identical:
 * `web/src/lib/rollup.ts`, iOS `UI/Rollup.swift`.
 */
enum class Grain(val param: String) {
    RAW("raw"),
    DAY("day"),
    HOUR("hour"),
}

/** Up to this many days the chart plots RAW readings (a fortnight is still ~1 point/pixel). */
const val RAW_MAX_DAYS = 14L

/** Bounded Show anyway window. TWIN: web rollup.ts ↔ iOS Rollup.swift. */
const val RAW_ESCAPE_DAYS = 366L

/** Up to this many days the chart plots HOUR buckets (a 90-day view = ~2160 exact buckets). */
const val HOUR_MAX_DAYS = 90L

/** Server bound on GET /measurements/daily (`Settings.rollup_max_days`) — a wider span 422s, so
 *  an "All" window must be clamped to it before fetching buckets. */
const val BUCKET_MAX_DAYS = 3660L

/**
 * Below this many readings in the visible window a series is SPARSE: the chart spans the window
 * the caller fetched instead of shrinking to the data (one reading used to render as "Add another
 * reading to see a trend." or as a dot pinned to the axis), the moving-average toggle hides, and
 * the analytics panel shows key figures only — a median, spread or distribution of three readings
 * is noise presented as a finding. A series whose known all-time total is below it also gets the
 * "N readings so far" nudge. Twin: web `SPARSE_READINGS`, iOS `sparseReadings`.
 */
const val SPARSE_READINGS = 5

/**
 * A bucketed window holding at most this many readings is fetched RAW instead.
 *
 * Buckets exist to make a DENSE window cheap. A sparse one gains nothing from them and loses a
 * lot: one mood reading at 90D charted as "hourly mean, shaded hourly range · n = 1 hour", and the
 * analytics panel called the window "summarised". The figure is also the promoted fetch's
 * `max_points`, so a promoted payload is never decimated and reading-level statistics over it stay
 * exact. Twin: web `RAW_PROMOTE_MAX_READINGS`, iOS `rawPromoteMaxReadings`.
 */
const val RAW_PROMOTE_MAX_READINGS = 1000

/** How many readings a bucketed window holds (Σ each bucket's own `count`). Twin: web/iOS
 *  `bucketReadingCount`. */
fun bucketReadingCount(buckets: List<MeasurementDailyOut>): Int = buckets.sumOf { it.count }

/**
 * Should this bucketed window be re-fetched as raw readings? Only when it holds any readings at all
 * (an empty window is empty either way — no second request) and no more than
 * [RAW_PROMOTE_MAX_READINGS]. The caller still applies the coverage gate first: counts from an
 * incomplete cache aren't trustworthy, and that case already falls back to raw.
 * Twin: web/iOS `shouldPromoteToRaw`.
 */
fun shouldPromoteToRaw(buckets: List<MeasurementDailyOut>): Boolean =
    bucketReadingCount(buckets) in 1..RAW_PROMOTE_MAX_READINGS

/**
 * The line under a sparse series' chart, or null when there is nothing to say. `total` is the
 * series' ALL-TIME reading count, and only when it is known exactly — a caller that can only say
 * "at least N" passes null, because "3 readings so far" over a 400-reading history is a lie.
 * Twin: web/iOS `sparseNudge` — the copy is pinned on all three.
 */
fun sparseNudge(total: Int?): String? {
    if (total == null || total < 1 || total >= SPARSE_READINGS) return null
    if (total == 1) return "1 reading so far · log another to start a trend"
    return "$total readings so far · statistics and patterns appear at $SPARSE_READINGS"
}

/** How many newest rows the all-time series probe asks for: the Measurements screen's
 *  one window-INDEPENDENT read, which supplies the newest reading (auto-fit, the empty-window
 *  line) and — when it comes back short — the series' exact all-time total (the nudge).
 *  Twin: iOS `seriesProbeLimit` (web's recent query uses the same 50). */
const val SERIES_PROBE_LIMIT = 50

/**
 * The series' exact all-time reading count from the probe, or null when it can't be known. Exact
 * only when the probe came back SHORT of its limit (every reading was returned) and LIVE: an
 * offline read is served from the vault snapshot, which ignores `limit` and holds only its 90-day
 * window, so "1 reading so far" computed from it could be false. Twin: iOS `seriesProbeTotal`;
 * web does the same check inline (MeasurementsPage's recent query).
 */
fun seriesProbeTotal(returned: Int, seriesCount: Int, live: Boolean): Int? =
    if (live && returned < SERIES_PROBE_LIMIT) seriesCount else null

/**
 * The window a caller FETCHED, as epoch ms (`startMs` null = "All", which has no start of its own).
 * Passed to [MeasurementChart] as its opt-in sparse domain: never the SELECTED range — in a
 * coverage fallback the chart holds a bounded raw window while the range says 1Y/All, and the axis
 * must never exceed the data actually loaded.
 * Twin: web `useMeasurementSeries`'s fetched window, iOS `ChartDomain` (UI/MeasurementChart.swift).
 */
data class ChartDomain(val startMs: Long?, val endMs: Long)

/** The chart grain for a visible span in days. */
fun grainForSpan(spanDays: Long): Grain = when {
    spanDays <= RAW_MAX_DAYS -> Grain.RAW
    spanDays <= HOUR_MAX_DAYS -> Grain.HOUR
    else -> Grain.DAY
}

/** The chart grain for a time-range selection ("All" has no start → widest = daily buckets). */
fun grainForRange(sel: TimeRangeSel, today: LocalDate = todayDate()): Grain {
    val (start, end) = rangeBounds(sel, today)
    if (start == null) return Grain.DAY
    return grainForSpan(ChronoUnit.DAYS.between(start, end))
}

/** How a bucketed chart must describe itself (empty for raw readings). */
fun grainLabel(grain: Grain): String = when (grain) {
    Grain.DAY -> "daily mean, shaded daily range"
    Grain.HOUR -> "hourly mean, shaded hourly range"
    Grain.RAW -> ""
}

/** The bucket's unit noun, for honest counts ("12 days" instead of "12 readings"). */
fun grainNoun(grain: Grain): String = if (grain == Grain.HOUR) "hour" else "day"

/** The bucket adjective, for relabelled figures ("daily range", "hourly mean"); "" for raw. */
fun grainAdjective(grain: Grain): String = when (grain) {
    Grain.DAY -> "daily"
    Grain.HOUR -> "hourly"
    Grain.RAW -> ""
}

/**
 * May we draw an aggregate chart at all? `complete == false` means the cache is missing or being
 * rebuilt (a restored, imported or newly-upgraded family) — rendering it would show a confidently
 * EMPTY chart over data that exists, so the caller must fall back to raw within a bounded window
 * instead.
 */
fun canRenderBuckets(coverage: RollupCoverage?): Boolean =
    coverage != null && coverage.complete && !coverage.rebuilding

/**
 * GET /measurements refuses a raw window holding more than 100,000 candidate readings with
 * 422 `raw_window_too_large` (a fortnight of 5-second heart rate is ~240k). Such a window is charted
 * from buckets instead — hour within [HOUR_MAX_DAYS], else day — under [rawRefusedNote], and never
 * re-asked raw (no "Show anyway": raw is exactly what was refused). Reading-level statistics stay
 * hidden over those buckets, as for any bucketed chart.
 * TWIN: web rollup.ts `isRawWindowRefusal`/`grainAfterRawRefusal`/`rawRefusedNote` (reason
 * "raw-too-large") ↔ iOS UI/Rollup.swift ↔ Python app/services/hubs/grain.py.
 */
const val RAW_REFUSED_REASON = "raw-too-large"

/** Is [error] DossierMD's own 422 `raw_window_too_large`? */
fun isRawWindowRefusal(error: Throwable?): Boolean {
    val http = error as? retrofit2.HttpException ?: return false
    return http.code() == 422 && httpDetailCode(http) == "raw_window_too_large"
}

/** The bucket grain a refused raw window is charted at. */
fun grainAfterRawRefusal(spanDays: Long): Grain = if (spanDays <= HOUR_MAX_DAYS) Grain.HOUR else Grain.DAY

/**
 * Must the ACTIVE series' raw window be read on its own? Only the series' own raw read can be
 * "too many readings" — the all-metric index can be refused because ANOTHER metric is dense (a
 * 5-second heart-rate logger viewing three weights). So a refused index never marks the series
 * refused: where a raw chart is needed (a raw-grain window, or buckets that cannot stand in) the
 * series is read alone, and only THAT refusal routes to [grainAfterRawRefusal].
 * TWIN: iOS UI/Rollup.swift `needsSeriesRawRead` (web reads the series alone already —
 * `rawSeriesQuery` in useMeasurementSeries.ts).
 */
fun needsSeriesRawRead(indexRefused: Boolean, grain: Grain, bucketsUsable: Boolean): Boolean =
    indexRefused && (grain == Grain.RAW || !bucketsUsable)

/** The one line under a chart that fell back from a refused raw window. */
fun rawRefusedNote(grain: Grain): String =
    "Too many readings to chart individually — showing ${grainAdjective(grain)} summaries."

/**
 * The line under a chart whose buckets can't stand in, so it is drawn from raw readings — or null
 * when those are every reading of the window ([clamped] to the last year = false, [sampled] = false):
 * then nothing is missing and there is nothing to say. [rebuilding]: the server gets further with each
 * read, so the screen asks again and the line goes by itself. Twin: iOS `coverageFallbackNote`; web
 * `fallbackNote` (its fallback is 30 days, with a "Show anyway").
 */
fun coverageFallbackNote(rebuilding: Boolean, clamped: Boolean, sampled: Boolean): String? {
    val shows = if (clamped) "the last year" else if (sampled) "a sample of your readings" else return null
    return if (rebuilding) "Preparing your full history. Until it's ready, this chart shows $shows."
    else "Your full history can't be shown right now. This chart shows $shows."
}

/** How long between two reads while the server prepares a history ([RollupCoverage.rebuilding]), and
 *  how many before the screen stops asking. Twin: iOS `historyRetrySeconds`/`historyRetries`; web polls while open. */
const val HISTORY_RETRY_MS = 3_000L
const val HISTORY_RETRIES = 60

/** Clamp a fetch window to at most [maxDays], keeping its END. Used for the server-bounded bucket
 *  fetch. Twin: web `clampWindow` (which returns the whole window; only the start can move). */
fun clampWindowStart(start: LocalDate?, end: LocalDate, maxDays: Long): LocalDate {
    val floor = end.minusDays(maxDays)
    return if (start != null && !start.isBefore(floor)) start else floor
}

/** One rollup bucket's EXACT extremes, drawn as a shaded band behind the mean line. A bucketed
 *  chart must always carry these: a bare mean line hides every excursion (a day averaging 6.5 can
 *  have spent hours above 10), a mean plus the bucket's true min–max does not. Twin: web
 *  `BucketPoint.bucketMin/bucketMax` / iOS `ChartBand`. */
data class ChartBand(val t: Long, val min: Double, val max: Double)

/**
 * Split the bands into contiguous runs, breaking wherever consecutive buckets are more than
 * [gapThreshold] apart. The chart draws ONE ribbon PER RUN: a single ribbon stretched across a
 * month with no readings would shade a range over a period that has none — inventing data, which
 * is the opposite of what the band is for. The line breaks on the same threshold.
 * Twin: web MeasurementChart `bandPaths` / iOS MeasurementChart's band runs.
 */
fun bandRuns(bands: List<ChartBand>, gapThreshold: Long): List<List<ChartBand>> {
    val runs = mutableListOf<MutableList<ChartBand>>()
    bands.sortedBy { it.t }.forEach { b ->
        val last = runs.lastOrNull()
        if (last != null && b.t - last.last().t <= gapThreshold) last.add(b)
        else runs.add(mutableListOf(b))
    }
    return runs
}

/** A first or last UTC bucket that an account window covers only in part: the bucket's own UTC
 *  [day]/[hour] (-1 for a day bucket) and the exact half-open slice of the window inside it.
 *  Twin: web `BucketEdge`, iOS `BucketEdge`. */
data class BucketEdge(val day: String, val hour: Int, val startMs: Long, val endMs: Long)

/** How a bucketed chart reads an exact account window from UTC-keyed buckets: the inclusive UTC
 *  dates to ask `/measurements/daily` for, and the 0–2 partial edge buckets to read exactly. */
data class BucketPlan(val start: String, val end: String, val edges: List<BucketEdge>)

private const val HOUR_MS = 3_600_000L
private const val DAY_MS = 86_400_000L

private fun utcDay(ms: Long): String = java.time.Instant.ofEpochMilli(ms).atOffset(java.time.ZoneOffset.UTC).toLocalDate().toString()

/**
 * Interior UTC buckets plus exact edge slices — the rule `app/services/hubs/series.py`
 * `window_buckets` already uses, so every zone gets the whole window at bucket resolution with
 * exact membership at both edges. A bucket the
 * window holds whole comes from the cache; the partial first and last ones are read from the
 * window's own readings only. A whole-hour zone needs no edge at hour grain; UTC needs none.
 * Twin: web `bucketPlan` (lib/rollup.ts), iOS `bucketPlan`; vectors tests/fixtures/measurement_bucket_plans_v1.json.
 */
fun bucketPlan(win: MeasurementWindow, grain: Grain): BucketPlan {
    val step = if (grain == Grain.HOUR) HOUR_MS else DAY_MS
    val startMs = win.startInstant.toEpochMilli()
    val endMs = win.endExclusiveInstant.toEpochMilli()
    val first = Math.floorDiv(startMs, step) * step
    val last = Math.floorDiv(endMs - 1, step) * step
    val edges = listOf(first, last).distinct()
        .filter { it < startMs || it + step > endMs }
        .map {
            BucketEdge(
                utcDay(it),
                if (grain == Grain.HOUR) java.time.Instant.ofEpochMilli(it).atOffset(java.time.ZoneOffset.UTC).hour else -1,
                maxOf(it, startMs), minOf(it + step, endMs),
            )
        }
    return BucketPlan(utcDay(first), utcDay(last), edges)
}

private fun bucketSpan(d: MeasurementDailyOut): Pair<Long, Long> {
    val start = LocalDate.parse(d.day).atStartOfDay(java.time.ZoneOffset.UTC).toInstant().toEpochMilli()
    return if (d.grain == "hour" && d.hour >= 0) Pair(start + d.hour * HOUR_MS, start + (d.hour + 1) * HOUR_MS)
    else Pair(start, start + DAY_MS)
}

/** Does the window hold this bucket WHOLE? Only those may contribute their cached aggregate.
 *  Twin: web/iOS `bucketWithin`. */
fun bucketWithin(d: MeasurementDailyOut, win: MeasurementWindow): Boolean {
    val (start, end) = bucketSpan(d)
    return start >= win.startInstant.toEpochMilli() && end <= win.endExclusiveInstant.toEpochMilli()
}

/** One edge slice's bucket, from `/measurements/summary` over exactly that slice — exact at any
 *  density, where a `max_points` read would decimate a dense day. Twin: web/iOS `edgeBucket`. */
fun edgeBucket(s: SeriesSummaryOut, edge: BucketEdge, grain: Grain): MeasurementDailyOut = MeasurementDailyOut(
    member_id = s.member_id.orEmpty(), metric_type = s.metric_type, custom_metric = s.custom_metric,
    day = edge.day, grain = if (grain == Grain.HOUR) "hour" else "day", hour = edge.hour,
    count = s.n, n_total = s.n_total, excluded_unconvertible = s.excluded_unconvertible,
    unavailable_reason = s.unavailable_reason,
    mean = s.mean, min = s.min, max = s.max, first = s.first, last = s.last,
    total = s.daily_totals?.total ?: s.mean?.let { it * s.n },
    unit = s.unit, mixed_units = s.mixed_units,
    value2_mean = s.value2?.mean, value2_min = s.value2?.min, value2_max = s.value2?.max,
)

/** The window's buckets: every cached bucket it holds whole, plus its edge buckets, in order.
 *  Twin: web/iOS `windowBuckets`. */
fun windowBuckets(days: List<MeasurementDailyOut>, win: MeasurementWindow, edges: List<MeasurementDailyOut>): List<MeasurementDailyOut> =
    (days.filter { bucketWithin(it, win) } + edges).sortedBy { bucketSpan(it).first }

/**
 * Map one bucket to a chart point. CHART ONLY — never work a statistic out from these (a bucket is not a
 * reading). An hour bucket is stamped at its own UTC hour, a day bucket at midday so it can't slide onto the neighbouring calendar day; the
 * bucket's unit rides along, and a cumulative metric (steps/distance/calories) plots the bucket's
 * exact SUM instead of its mean, with no range band (a total has no spread). [within] (the window
 * the buckets were planned over) clamps the stamp into it: an edge bucket's midday can fall outside
 * the slice it summarises. Whole buckets never move.
 * Twin: web `bucketToPoint` / iOS `bucketToPoint`.
 */
fun bucketToPoint(d: MeasurementDailyOut, cumulative: Boolean = false, within: MeasurementWindow? = null): MeasurementOut? {
    if (d.count <= 0 || d.unavailable_reason != null || d.mixed_units) return null
    val total = d.total?.takeIf { it.isFinite() } ?: return null
    val mean = d.mean
    if (!cumulative && (mean?.isFinite() != true || d.min?.isFinite() != true || d.max?.isFinite() != true)) return null
    val value = if (cumulative) total else mean ?: return null
    return MeasurementOut(
        id = "rollup:${d.member_id}:${d.metric_type}:${d.custom_metric ?: ""}:${d.day}:${d.hour}",
        member_id = d.member_id, metric_type = d.metric_type, custom_metric = d.custom_metric,
        unit = d.unit, measured_at = bucketInstant(d, within, cumulative), value = value,
        value2 = if (cumulative) null else d.value2_mean, source = "device",
    )
}

/** TWIN: web bucketToPoint's range, iOS bucketToBand. Invalid buckets are gaps. */
fun bucketToBand(d: MeasurementDailyOut, cumulative: Boolean = false, within: MeasurementWindow? = null): ChartBand? {
    if (cumulative || bucketToPoint(d) == null) return null
    val lo = d.min ?: return null
    val hi = d.max ?: return null
    return ChartBand(measuredMillis(bucketInstant(d, within)), lo, hi)
}

/** A bucket's OWN timestamp: `hour` is 0-23 (UTC) for an hour bucket, -1 for a whole day,
 *  which stands at noon in the display zone so every label names the bucket's own day —
 *  clamped into [within] when given. A day's total stands on its own date, or two UTC days would be
 *  added into one account day; only what the window's last day already holds of the next UTC day joins it. */
private fun bucketInstant(d: MeasurementDailyOut, within: MeasurementWindow? = null, cumulative: Boolean = false): String {
    val hourly = d.grain == "hour" && d.hour >= 0
    if (cumulative && !hourly) {
        val last = within?.let { accountDay(it.endExclusiveInstant.toEpochMilli() - 1).toString() }
        return civilNoonIso(if (last != null && last < d.day) last else d.day)
    }
    val nominal = if (hourly) "${d.day}T%02d:00:00Z".format(d.hour) else civilNoonIso(d.day)
    if (within == null) return nominal
    val ms = java.time.Instant.parse(nominal).toEpochMilli()
    val clamped = ms.coerceIn(within.startInstant.toEpochMilli(), within.endExclusiveInstant.toEpochMilli() - 1)
    return if (clamped == ms) nominal else java.time.Instant.ofEpochMilli(clamped).toString()
}
