package com.dossiermd.ui

import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.RollupCoverage
import com.dossiermd.data.offline.OfflinePolicy
import java.time.Instant
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit
import retrofit2.HttpException

/*
 * Where the at-a-glance measurement cards get their data. A dense series used to be read in full
 * just to draw a small line. The index names every series and holds its newest readings (a small
 * history comes back whole); day buckets draw the lines it cannot. A bucket is never a headline:
 * it has no reading identity and cannot pair a systolic with its own diastolic.
 * TWIN: web lib/tileSeries.ts ↔ iOS UI/TileSeries.swift.
 */

/** The server's default `GET /measurements` window, which the raw cards have always read. */
const val TILE_WINDOW_DAYS = 90L

/** Leaves the raw fallback and its saved copy room inside [OfflinePolicy.READ_DEADLINE_MS]. */
private const val TILE_BUCKETS_DEADLINE_MS = 6_000L

/** One line per series; a custom series with two units is two scales. The bucket's half of
 *  [measurementComputationKey]. */
internal fun tileSeriesKey(d: MeasurementDailyOut): String =
    seriesKeyOfBucket(d) + if (d.metric_type == "other") "\u001f${d.unit.orEmpty()}" else ""

/** The inclusive UTC dates of the last [TILE_WINDOW_DAYS] days. */
internal fun tileFetchWindow(now: Instant = Instant.now()): Pair<String, String> =
    now.minus(TILE_WINDOW_DAYS, ChronoUnit.DAYS).atOffset(ZoneOffset.UTC).toLocalDate().toString() to
        now.atOffset(ZoneOffset.UTC).toLocalDate().toString()

/** Can the buckets draw every line? */
internal fun tileBucketsDraw(coverage: RollupCoverage?, days: List<MeasurementDailyOut>): Boolean =
    canRenderBuckets(coverage) && coverage?.truncated != true && days.none { it.mixed_units }

internal data class TileLine(val values: List<Double>, val count: Int, val excluded: Int)

/** One series' line from its day buckets; [count][TileLine.count] and [excluded][TileLine.excluded]
 *  describe the whole window, as a raw line's do. [unit] is the account's display unit, or null to
 *  keep the bucket's own. */
internal fun bucketTileLine(days: List<MeasurementDailyOut>, latest: MeasurementOut, unit: String?): TileLine {
    val key = measurementComputationKey(latest)
    val cumulative = isCumulativeMetric(latest.metric_type, latest.custom_metric)
    val own = days.filter { tileSeriesKey(it) == key }.sortedBy { it.day }
    return TileLine(
        own.mapNotNull { d -> (if (unit == null) d else measurementDailyForDisplay(d, unit))?.let { bucketToPoint(it, cumulative)?.value } },
        own.sumOf { it.n_total }, own.sumOf { it.excluded_unconvertible },
    )
}

/** One person's last 90 days for the cards that draw every series. */
internal data class PersonReadings(
    /** Every reading when [days] is null; else each series' first and newest ones. */
    val readings: List<MeasurementOut>,
    /** Day buckets for the lines [readings] cannot draw; empty when neither they nor the raw
     *  window could be read, so only latest figures are shown. */
    val days: List<MeasurementDailyOut>? = null,
)

/** The buckets a series' line needs, or null when [rows] already holds every one of its readings.
 *  TWIN: iOS UI/TileSeries.swift. */
internal fun lineDays(rows: List<MeasurementOut>, days: List<MeasurementDailyOut>?): List<MeasurementDailyOut>? {
    if (days == null || rows.isEmpty()) return null
    val key = measurementComputationKey(rows.first())
    val own = days.filter { tileSeriesKey(it) == key }
    return own.takeUnless { it.sumOf { d -> d.n_total } in 1..rows.size }
}

/** Where a card's chart may stamp its buckets. A UTC day's midday can fall past the account's next
 *  midnight, where the chart stops, so the newest day would not be drawn. TWIN: iOS UI/TileSeries.swift. */
internal fun cardBucketWindow(zone: java.time.ZoneId = displayZone(), now: Instant = Instant.now()): MeasurementWindow =
    measurementFetchBounds(TimeRangeSel(preset = "all"), zone, now)

/** The inclusive UTC dates [window] touches. */
private fun utcDates(window: MeasurementWindow): Pair<String, String> =
    window.startInstant.atOffset(ZoneOffset.UTC).toLocalDate().toString() to
        window.endExclusiveInstant.minusMillis(1).atOffset(ZoneOffset.UTC).toLocalDate().toString()

/** One dense series' hour buckets over [window] ([cardHourWindow]); null when they cannot draw it, empty when it holds nothing. TWIN: iOS UI/TileSeries.swift. */
internal suspend fun DossierMDRepository.hourBuckets(familyId: String, latest: MeasurementOut, window: MeasurementWindow): List<MeasurementDailyOut>? {
    val (start, end) = utcDates(window)
    val daily = measurementsDaily(
        familyId, latest.member_id, latest.metric_type, latest.custom_metric, grain = "hour", start = start, end = end)
    val key = measurementComputationKey(latest)
    // The request is whole UTC dates: an hour before the window would draw a part of a day as its total.
    return daily.days.filter { tileSeriesKey(it) == key && bucketWithin(it, window) }.takeIf { tileBucketsDraw(daily.coverage, it) }
}

/** A card's chart point for a bucket. A day's total stands on its own date, or two UTC days would be
 *  added into one local day; only what the account's today already holds of tomorrow's joins it. TWIN: iOS UI/TileSeries.swift. */
internal fun cardBucketPoint(d: MeasurementDailyOut, cumulative: Boolean, zone: java.time.ZoneId = displayZone(), now: Instant = Instant.now()): MeasurementOut? {
    // An hour has begun, so it is never past the chart's edge.
    if (d.grain == "hour") return bucketToPoint(d, cumulative)
    val point = bucketToPoint(d, cumulative, cardBucketWindow(zone, now))
    if (!cumulative) return point
    // West of UTC the newest UTC day may be the account's tomorrow; what it holds belongs to today.
    val day = minOf(java.time.LocalDate.parse(d.day), now.atZone(zone).toLocalDate())
    return point?.copy(measured_at = day.atTime(12, 0).atZone(zone).toInstant().toString())
}

/** The window a bucketed card draws by the hour, or null for days: a short one, whose days are too few
 *  points for a trend, and any window of day totals, which only hours can cut at the account's midnight.
 *  TWIN: iOS UI/TileSeries.swift. */
internal fun cardHourWindow(shown: MeasurementWindow?, cumulative: Boolean): MeasurementWindow? =
    if (cumulative) shown?.let { clampMeasurementWindow(it, HOUR_MAX_DAYS.toInt()) }
    else shown?.takeIf { (it.calendarDays ?: Int.MAX_VALUE) <= RAW_MAX_DAYS }

/** How one bucketed series' chart is drawn over the shown window: its [readings], else its [hours] (empty: it holds nothing), else
 *  the day buckets the card already has (both null). TWIN: iOS UI/TileSeries.swift. */
internal data class CardLine(val readings: List<MeasurementOut>? = null, val hours: List<MeasurementDailyOut>? = null)

/** Readings when the window holds few enough of them ([shouldPromoteToRaw]: a daily weight is not an
 *  hourly mean), hours where [cardHourWindow] asks for them. [days] are the series' own buckets for the
 *  last [TILE_WINDOW_DAYS] days, so an older window is read by the hour to count it. The readings never come
 *  from the saved copy, which is thinned, and the server's refusal is thrown, never drawn over. TWIN: iOS UI/TileSeries.swift. */
internal suspend fun DossierMDRepository.cardLine(
    familyId: String, latest: MeasurementOut, days: List<MeasurementDailyOut>, shown: MeasurementWindow, cumulative: Boolean,
    now: Instant = Instant.now(),
): CardLine {
    val window = clampMeasurementWindow(shown, TILE_WINDOW_DAYS.toInt())
    val (start, end) = utcDates(window)
    val key = measurementComputationKey(latest)
    // Read-safe: without the readings, the buckets are drawn and named as buckets.
    suspend fun readings(maxPoints: Int? = RAW_PROMOTE_MAX_READINGS) = boundedRead(TILE_BUCKETS_DEADLINE_MS) {
        rawApi.measurements(familyId, latest.member_id, latest.metric_type, customMetric = latest.custom_metric,
            start = window.start, end = window.end, maxPoints = maxPoints, tz = window.tz)
    }.onFailure(::throwRefusal).getOrNull()?.filter { measurementComputationKey(it) == key }?.sortedBy { it.measured_at }?.takeIf { it.isNotEmpty() }
    val held = start >= tileFetchWindow(now).first
    val few = held && shouldPromoteToRaw(days.filter { it.day in start..end })
    if (few) readings()?.let { return CardLine(readings = it) }
    // Where midnight is not on the hour (India), no bucket ends with the day: its total needs every reading.
    val offTheHour = listOf(window.startInstant, window.endExclusiveInstant).any { it.epochSecond % 3600 != 0L }
    if (cumulative && offTheHour) readings(maxPoints = null)?.let { return CardLine(readings = it) }
    // Read-safe: without the hours, the day buckets are drawn and named as days.
    val hours = (if (held) cardHourWindow(shown, cumulative) else window)?.let { win ->
        boundedRead(TILE_BUCKETS_DEADLINE_MS) { hourBuckets(familyId, latest, win) }.onFailure(::throwRefusal).getOrNull()
    }
    if (!few && hours != null && shouldPromoteToRaw(hours)) readings()?.let { return CardLine(readings = it) }
    // The card's own days say nothing about an older window.
    if (!held && hours == null) throw java.io.IOException("This range could not be read.")
    return CardLine(hours = hours?.takeUnless { held && it.isEmpty() })
}

/** Signed out, not allowed, or a reading that can't be opened: an answer, not a reason to draw something else. */
private fun throwRefusal(error: Throwable) {
    if (error is HttpException && error.code() in listOf(401, 403, 409)) throw error
}

/** What a card says where a series' line could not be read. TWIN: iOS UI/TileSeries.swift. */
internal const val LINE_UNAVAILABLE = "The trend isn't available right now. Open Measurements to see it."
/** Time in range needs every reading, and the saved copy is thinned. TWIN: iOS UI/TileSeries.swift. */
internal const val GLUCOSE_NEEDS_CONNECTION = "Individual glucose analytics need a connection."
/** A bucketed cumulative tile whose latest day has no delivered total. TWIN: web MeasurementSparklines. */
internal const val DAY_TOTAL_UNAVAILABLE = "Latest total unavailable in this window"

/**
 * The person page's and Me's one measurements read. The raw 90-day window is read only when the
 * index is not whole and the buckets cannot draw (an unbuilt, rebuilding or truncated cache, mixed
 * units, a failed read). TWIN: iOS UI/TileSeries.swift `personReadings`.
 */
internal suspend fun DossierMDRepository.personReadings(familyId: String, memberId: String): PersonReadings {
    val started = System.nanoTime()
    val index = api.measurementIndex(familyId, memberId)
    if (index.complete) return PersonReadings(index.readings)
    val (start, end) = tileFetchWindow()
    // Read-safe: without buckets the raw window below is read.
    val daily = boundedRead(TILE_BUCKETS_DEADLINE_MS) {
        measurementsDaily(familyId, memberId, metricType = null, grain = "day", start = start, end = end)
    }.getOrNull()
    if (daily != null && tileBucketsDraw(daily.coverage, daily.days)) return PersonReadings(index.readings, daily.days)
    val left = OfflinePolicy.READ_DEADLINE_MS - 1_000L - (System.nanoTime() - started) / 1_000_000L
    return boundedRead(left.coerceAtLeast(1L)) { measurements(familyId, memberId) }.fold(
        { PersonReadings(it) },
        { error ->
            throwRefusal(error)
            PersonReadings(index.readings, emptyList())
        },
    )
}
