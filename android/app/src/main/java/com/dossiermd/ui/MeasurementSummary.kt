package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.ResolvedRangeOut
import com.dossiermd.data.SeriesSummaryOut
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.temporal.ChronoUnit

/*
 * The one pure presentation adapter over the server's complete window summary
 * (SeriesSummaryOut). It checks a response belongs to the scope on screen, projects it for
 * display and classifies single observations against the response's SERVER-RESOLVED range.
 * It never reduces readings into a statistic and never resolves a band locally.
 *
 * TWIN: web lib/measurementSummary.ts ↔ iOS UI/MeasurementSummary.swift (same copy, scope rules
 * and classifier). Python authority: app/services/measurement_policy.py classify_component /
 * classify_range.
 */

const val SUMMARY_POLICY_VERSION = 1
const val SUMMARY_CANONICAL_VERSION = 1

const val SUMMARY_UNAVAILABLE = "Measurement summary unavailable."
const val SUMMARY_UNAVAILABLE_OFFLINE = "Summary unavailable offline for this window"
const val SUMMARY_UNSUPPORTED = "This summary version is not supported."
const val SUMMARY_SPARSE = "More readings are needed. GMI, variability and range shares appear from 5 readings in this window."
const val SUMMARY_ESTIMATE = "Estimate from logged readings"
const val SUMMARY_TIME_WEIGHTED = "Time-weighted between readings; each gap contributes at most 30 minutes."
const val SUMMARY_SHARE_OF_READINGS = "Share of readings"
const val SUMMARY_SHARE_OF_LOGGED_DAYS = "Share of logged days"
const val SUMMARY_CONSENSUS_BANDS = "Consensus bands"
const val SUMMARY_NOT_COMPARABLE = "Not enough data to compare these windows."
const val SUMMARY_STAGE2_READING = "Reading in the stage 2 range"
const val SUMMARY_BP_TARGET_PROMPT = "Set a personal blood pressure target with your clinician."

/** `Latest reading · {date/time}` — the caller formats the instant in the account format. */
fun latestReadingLabel(formattedDateTime: String): String = "Latest reading · $formattedDateTime"

/** `14-day average · {start}–{end} · per reading` (`per logged day` for daily totals). */
fun windowAverageLabel(formattedStart: String, formattedEnd: String, dailyTotal: Boolean = false): String =
    "14-day average · $formattedStart–$formattedEnd · ${if (dailyTotal) "per logged day" else "per reading"}"

data class SummaryScope(
    val memberId: String,
    val metric: String,
    val customMetric: String?,
    /** Exact custom subseries unit; the canonical unit for known metrics. */
    val unit: String?,
    val window: MeasurementWindow,
    val histBins: Int,
    val agpSlots: Int,
)

/** Label-only, capture and non-glucose analytics read hist 12 / AGP 0; glucose analytics adds AGP 48. */
const val SUMMARY_HIST_BINS = 12
const val SUMMARY_AGP_SLOTS = 48

/** The canonical unit of a known metric, or the custom subseries' own unit. TWIN: web `summaryUnitFor`. */
fun summaryUnitFor(metric: String, customUnit: String?): String? =
    if (metric == "other") customUnit.orEmpty() else MEASUREMENT_REGISTRY_V1[metric]?.canonical_unit

fun summaryScope(
    memberId: String,
    metric: String,
    customMetric: String?,
    customUnit: String?,
    window: MeasurementWindow,
    histBins: Int = SUMMARY_HIST_BINS,
    agpSlots: Int = 0,
): SummaryScope = SummaryScope(memberId, metric, customMetric, summaryUnitFor(metric, customUnit), window, histBins, agpSlots)

/** Pick this scope's series out of the endpoint's array (exact unit for a custom series). */
fun selectScopeSummary(rows: List<SeriesSummaryOut>?, scope: SummaryScope): SeriesSummaryOut? =
    rows?.firstOrNull {
        it.member_id == scope.memberId && it.metric_type == scope.metric &&
            it.custom_metric == scope.customMetric && it.unit == scope.unit
    }

/** One account day as a window, for a capture's proposed instant; null when unparsable. */
fun accountDayWindow(iso: String, zone: ZoneId): MeasurementWindow? {
    val day = summaryInstant(iso)?.atZone(zone)?.toLocalDate()?.toString() ?: return null
    return runCatching { measurementFetchBounds(TimeRangeSel("custom", day, day), zone) }.getOrNull()
}

/** The label-only policy scope for a capture draft (its person, series and proposed day). */
fun captureScope(draft: CaptureDraft, zone: ZoneId): SummaryScope? =
    accountDayWindow(draft.measuredAt, zone)?.let { summaryScope(draft.memberId, draft.metric, draft.customMetric, draft.unit, it) }

/** The visible-span scope for rows of ONE series: their oldest to newest account dates. */
fun visibleSpanScope(rows: List<MeasurementOut>, zone: ZoneId): SummaryScope? {
    val first = rows.firstOrNull() ?: return null
    val dates = rows.mapNotNull { summaryInstant(it.measured_at)?.atZone(zone)?.toLocalDate() }.sorted()
    if (dates.isEmpty()) return null
    val window = runCatching {
        measurementFetchBounds(TimeRangeSel("custom", dates.first().toString(), dates.last().toString()), zone)
    }.getOrNull() ?: return null
    return summaryScope(first.member_id, first.metric_type, first.custom_metric, first.unit, window)
}

/** The series identity rows are grouped by for per-reading policy reads. */
fun summarySeriesKey(m: MeasurementOut): String =
    "${m.member_id}|${m.metric_type}|${m.custom_metric.orEmpty()}|${if (m.metric_type == "other") m.unit.orEmpty() else ""}"

sealed class SummaryState {
    data class Ready(val summary: SeriesSummaryOut) : SummaryState()
    /** [pending]: the read has not answered yet. */
    data class Unavailable(val message: String = SUMMARY_UNAVAILABLE, val pending: Boolean = false) : SummaryState()
    data class Unsupported(val message: String = SUMMARY_UNSUPPORTED) : SummaryState()
}

/** Gson writes an explicit JSON null into a non-null Kotlin list; read it as empty. */
private fun <T> List<T>?.gsonList(): List<T> = this ?: emptyList()

internal fun summaryInstant(iso: String?): Instant? = iso?.let {
    runCatching { OffsetDateTime.parse(it).toInstant() }.getOrNull() ?: runCatching { Instant.parse(it) }.getOrNull()
}

/**
 * A response is interpretable only for the exact scope that asked for it: same person, series,
 * unit, both requested instants and zone, known versions and `complete == true`. Observation
 * start/end are facts, not the request — they are never compared here.
 */
fun summaryForScope(summary: SeriesSummaryOut?, scope: SummaryScope): SummaryState {
    if (summary == null) return SummaryState.Unavailable()
    val policy = summary.policy_version ?: return SummaryState.Unavailable()
    val canonical = summary.canonical_version ?: return SummaryState.Unavailable()
    if (policy != SUMMARY_POLICY_VERSION || canonical != SUMMARY_CANONICAL_VERSION) return SummaryState.Unsupported()
    if (!summary.complete) return SummaryState.Unavailable()
    if (summary.member_id != scope.memberId || summary.metric_type != scope.metric ||
        summary.custom_metric != scope.customMetric || summary.unit != scope.unit) return SummaryState.Unavailable()
    val start = summaryInstant(summary.window_start) ?: return SummaryState.Unavailable()
    val end = summaryInstant(summary.window_end_exclusive) ?: return SummaryState.Unavailable()
    if (summary.tz != scope.window.tz || start != scope.window.startInstant || end != scope.window.endExclusiveInstant) {
        return SummaryState.Unavailable()
    }
    return SummaryState.Ready(summary)
}

/**
 * Display-only projection (never stored as a canonical DTO): absolute values, range edges,
 * profile and histogram convert once; spreads and deltas scale without an offset; percentages,
 * GMI, CV, counts, timestamps and codes stay. Null when a supplied number cannot be shown.
 * Consensus tables stay per unit. A custom series or the canonical unit returns the input.
 */
fun summaryForDisplay(summary: SeriesSummaryOut, displayUnit: String): SeriesSummaryOut? {
    val metric = summary.metric_type
    val to = normaliseMeasurementUnit(metric, displayUnit)
    if (metric == "other" || to == null || to == normaliseMeasurementUnit(metric, summary.unit)) return summary
    var failed = false
    fun conv(v: Double?, kind: String = "value", from: String? = summary.unit): Double? {
        if (v == null) return null
        val out = metricValueOrNull(metric, v, from, to, kind)
        if (out == null) failed = true
        return out ?: v
    }
    fun convD(v: Double, kind: String = "value"): Double = conv(v, kind) ?: v
    val range = summary.resolved_range?.let { r ->
        val from = r.unit ?: summary.unit
        r.copy(unit = to, low = conv(r.low, from = from), high = conv(r.high, from = from), target = conv(r.target, from = from),
            value2_low = conv(r.value2_low, from = from), value2_high = conv(r.value2_high, from = from))
    }
    val out = summary.copy(
        unit = to,
        mean = conv(summary.mean), min = conv(summary.min), max = conv(summary.max), first = conv(summary.first),
        last = conv(summary.last), median = conv(summary.median), p25 = conv(summary.p25), p75 = conv(summary.p75),
        sd = conv(summary.sd, "spread"), sd_population = conv(summary.sd_population, "spread"),
        histogram = summary.histogram.gsonList().map { it.copy(lo = convD(it.lo), hi = convD(it.hi)) },
        by_hour = summary.by_hour.gsonList().map { it.copy(mean = convD(it.mean)) },
        by_weekday = summary.by_weekday.gsonList().map { it.copy(mean = convD(it.mean)) },
        profile = summary.profile.gsonList().map { it.copy(p5 = conv(it.p5), p25 = conv(it.p25), p50 = conv(it.p50), p75 = conv(it.p75), p95 = conv(it.p95)) },
        value2 = summary.value2?.let { v ->
            v.copy(mean = convD(v.mean), min = convD(v.min), max = convD(v.max), first = convD(v.first), last = convD(v.last),
                median = conv(v.median), p25 = conv(v.p25), p75 = conv(v.p75), sd = conv(v.sd, "spread"),
                sd_population = conv(v.sd_population, "spread"),
                histogram = v.histogram.gsonList().map { it.copy(lo = convD(it.lo), hi = convD(it.hi)) },
                by_hour = v.by_hour.gsonList().map { it.copy(mean = convD(it.mean)) },
                by_weekday = v.by_weekday.gsonList().map { it.copy(mean = convD(it.mean)) },
                trend = v.trend?.let { t -> t.copy(delta = convD(t.delta, "spread")) })
        },
        resolved_range = range,
        latest = summary.latest?.let { it.copy(value = convD(it.value), value2 = conv(it.value2)) },
        trend = summary.trend?.let { it.copy(delta = convD(it.delta, "spread")) },
        verdicts = summary.verdicts.gsonList().map { it.copy(value = conv(it.value), value2 = conv(it.value2)) },
        urgency = summary.urgency?.let { it.copy(value = conv(it.value), value2 = conv(it.value2)) },
        // Band edges follow the display unit; counts, seconds and inclusivity are facts and stay.
        bands = summary.bands.gsonList().map { b ->
            b.copy(unit = to, lo = conv(b.lo, from = b.unit ?: summary.unit), hi = conv(b.hi, from = b.unit ?: summary.unit))
        },
        // Cumulative metrics have no affine offset, so totals and spreads scale only.
        daily_totals = summary.daily_totals?.let { d ->
            d.copy(mean = convD(d.mean), min = convD(d.min), max = convD(d.max), first = convD(d.first), last = convD(d.last),
                median = conv(d.median), p25 = conv(d.p25), p75 = conv(d.p75), total = convD(d.total, "spread"),
                sd = conv(d.sd, "spread"), sd_population = conv(d.sd_population, "spread"),
                histogram = d.histogram.gsonList().map { it.copy(lo = convD(it.lo), hi = convD(it.hi)) },
                by_weekday = d.by_weekday.gsonList().map { it.copy(mean = convD(it.mean)) })
        },
    )
    return if (failed) null else out
}

/** The share-method caption for a response's `range_method`; null when unavailable. */
fun summaryMethodLabel(method: String?): String? = when (method) {
    "time_weighted_linear_gap_capped_30m" -> SUMMARY_TIME_WEIGHTED
    "per_reading" -> SUMMARY_SHARE_OF_READINGS
    "per_account_day" -> SUMMARY_SHARE_OF_LOGGED_DAYS
    else -> null
}

/** Python `component_reference_reason`: why a component cannot be classified, or null. */
fun componentReferenceReason(range: ResolvedRangeOut, field: String): String? {
    val second = field == "value2"
    val states = if (second) listOf(range.states.value2_low, range.states.value2_high) else listOf(range.states.low, range.states.high)
    if ("unavailable" in states) return "reference_unavailable"
    val low = if (second) range.value2_low else range.low
    val high = if (second) range.value2_high else range.high
    // A partial override can cross the remaining fallback edge: never classify an inverted band.
    if (low != null && high != null && low > high) return "reference_unavailable"
    return if ("available" in states) null else "no_reference"
}

/**
 * Python `classify_component`: a verdict against the person's own edges only (user-owned
 * ranges). An available edge is included. "normal" (within) needs BOTH edges; with one edge only the
 * outside direction is reported (above the high / below the low), otherwise there is no verdict -
 * a blank side is "no limit stated", never an invitation to assume one.
 */
fun classifyComponent(value: Double, range: ResolvedRangeOut, field: String): String? {
    if (!value.isFinite() || componentReferenceReason(range, field) != null) return null
    val second = field == "value2"
    val low = if (second) range.value2_low else range.low
    val high = if (second) range.value2_high else range.high
    if (high != null && value > high) return "high"
    if (low != null && value < low) return "low"
    return if (low != null && high != null) "normal" else null
}

/** Python `component_band_complete`: the person's own band for [field] has BOTH edges and can be judged. */
fun componentBandComplete(range: ResolvedRangeOut, field: String): Boolean {
    val second = field == "value2"
    val low = if (second) range.value2_low else range.low
    val high = if (second) range.value2_high else range.high
    return componentReferenceReason(range, field) == null && low != null && high != null
}

/**
 * Python `classify_range`: high wins a split; a missing partner is never Normal. [paired] forces a
 * two-value metric (blood pressure): "normal" then needs BOTH pairs. Left null it is inferred from
 * the range (a diastolic edge present), as before.
 */
fun classifyRange(value: Double, value2: Double?, range: ResolvedRangeOut, paired: Boolean? = null): String? {
    val isPaired = paired ?: (range.states.value2_low != "absent" || range.states.value2_high != "absent")
    if (!isPaired) return classifyComponent(value, range, "value")
    // A failed conversion / inverted band on either pair is never judged.
    if ("reference_unavailable" in listOf(componentReferenceReason(range, "value"), componentReferenceReason(range, "value2"))) return null
    val primary = classifyComponent(value, range, "value")
    val secondary = value2?.let { classifyComponent(it, range, "value2") }
    if (primary == "high" || secondary == "high") return "high"
    if (primary == "low" || secondary == "low") return "low"
    return if (primary == "normal" && secondary == "normal") "normal" else null
}

private fun inWindow(iso: String, s: SeriesSummaryOut): Boolean {
    val t = summaryInstant(iso) ?: return false
    val start = summaryInstant(s.window_start) ?: return false
    val end = summaryInstant(s.window_end_exclusive) ?: return false
    return !t.isBefore(start) && t.isBefore(end)
}

private fun sameSeries(memberId: String, metric: String, custom: String?, s: SeriesSummaryOut): Boolean =
    memberId == s.member_id && metric == s.metric_type && custom == s.custom_metric

/**
 * One saved observation against the delivered canonical policy (never a display-projected
 * summary). Null means the label is unavailable. A cumulative series is null too: its band is
 * a per-DAY total (server basis "daily_total"), and one logged amount is not a day's total.
 */
fun readingStatus(reading: MeasurementOut, policyState: SummaryState): String? {
    val s = (policyState as? SummaryState.Ready)?.summary ?: return null
    if (isCumulativeMetric(reading.metric_type, reading.custom_metric) || s.daily_totals != null) return null
    val range = s.resolved_range ?: return null
    if (!sameSeries(reading.member_id, reading.metric_type, reading.custom_metric, s) || !inWindow(reading.measured_at, s)) return null
    val c = measurementForComputation(reading) ?: return null
    val unitMatches = if (s.metric_type == "other") c.unit.orEmpty() == s.unit.orEmpty() else c.unit == range.unit
    if (!unitMatches) return null
    return classifyRange(c.value, c.value2, range, paired = reading.metric_type == "blood_pressure")
}

data class CaptureDraft(
    val memberId: String,
    val metric: String,
    val customMetric: String?,
    val unit: String?,
    val measuredAt: String,
    val value: Double,
    val value2: Double?,
)

/**
 * An unsaved draft against the same validated canonical policy; never joins saved rows.
 * Null for a cumulative series, whose band is a per-day total (see `readingStatus`).
 */
fun captureStatus(draft: CaptureDraft, policyState: SummaryState): String? {
    val s = (policyState as? SummaryState.Ready)?.summary ?: return null
    if (isCumulativeMetric(draft.metric, draft.customMetric) || s.daily_totals != null) return null
    val range = s.resolved_range ?: return null
    if (!sameSeries(draft.memberId, draft.metric, draft.customMetric, s) || !inWindow(draft.measuredAt, s)) return null
    if (draft.metric == "other" && draft.unit.orEmpty() != s.unit.orEmpty()) return null
    val to = range.unit ?: s.unit
    fun convert(v: Double): Double? = (convertMetricValueChecked(draft.metric, v, draft.unit, to) as? ConversionResult.Ok)?.value
    val value = convert(draft.value) ?: return null
    val value2 = if (draft.value2 == null) null else (convert(draft.value2) ?: return null)
    return classifyRange(value, value2, range, paired = draft.metric == "blood_pressure")
}

sealed class SummaryComparison {
    data class Ready(val current: Double, val previous: Double, val delta: Double) : SummaryComparison()
    object Insufficient : SummaryComparison()
}

private fun accountDays(s: SeriesSummaryOut): Long? {
    val zone = runCatching { ZoneId.of(s.tz) }.getOrNull() ?: return null
    val start = summaryInstant(s.window_start)?.atZone(zone)?.toLocalDate() ?: return null
    val end = summaryInstant(s.window_end_exclusive)?.atZone(zone)?.toLocalDate() ?: return null
    return ChronoUnit.DAYS.between(start, end)
}

/**
 * Two adjacent, equally sized account-calendar windows of one series under one policy.
 * Delta is `current - previous` (never a relative change); anything else is insufficient.
 */
fun compareMeasurementSummaries(current: SeriesSummaryOut?, previous: SeriesSummaryOut?, basis: String): SummaryComparison {
    if (current == null || previous == null) return SummaryComparison.Insufficient
    for (s in listOf(current, previous)) {
        if (!s.complete || s.policy_version != SUMMARY_POLICY_VERSION || s.canonical_version != SUMMARY_CANONICAL_VERSION ||
            s.analytics_tier != "full") return SummaryComparison.Insufficient
    }
    if (current.member_id != previous.member_id || current.metric_type != previous.metric_type ||
        current.custom_metric != previous.custom_metric || current.unit != previous.unit || current.tz != previous.tz) {
        return SummaryComparison.Insufficient
    }
    val adjacent = summaryInstant(previous.window_end_exclusive)?.let { it == summaryInstant(current.window_start) } == true
    val days = accountDays(current)
    if (!adjacent || days == null || days != accountDays(previous)) return SummaryComparison.Insufficient
    val (a, b) = if (basis == "window_mean") {
        (current.daily_totals?.mean ?: current.mean) to (previous.daily_totals?.mean ?: previous.mean)
    } else {
        if (current.range_method != previous.range_method ||
            current.percentages?.denominator_unit != previous.percentages?.denominator_unit ||
            current.resolved_range != previous.resolved_range) return SummaryComparison.Insufficient
        current.percentages?.within to previous.percentages?.within
    }
    if (a == null || b == null || !a.isFinite() || !b.isFinite()) return SummaryComparison.Insufficient
    return SummaryComparison.Ready(a, b, a - b)
}
