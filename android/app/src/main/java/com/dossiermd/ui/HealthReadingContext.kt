package com.dossiermd.ui

import com.dossiermd.data.ApiService
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.SleepEntryOut
import java.time.Instant
import kotlinx.coroutines.withTimeout

/** Complete, bounded seven-day window; never turn a truncated first page into "no recent data". */
internal suspend fun readHealthContext(api: ApiService, family: String, member: String, now: Instant): List<MeasurementOut> = withTimeout(20_000) {
    val startAt = now.minusSeconds(7 * 24 * 60 * 60)
    val start = startAt.toString()
    val measurementBounds = measurementRequestBounds(start = start, end = now.toString())
    val result = mutableListOf<MeasurementOut>()
    var offset = 0
    do {
        val page = api.measurements(family, member, start = measurementBounds.start, end = measurementBounds.end, limit = 500, offset = offset, tz = measurementBounds.tz)
        result.addAll(page.filter { row ->
            val at = measurementInstant(row.measured_at)
            row.member_id == member && at != null && !at.isBefore(startAt) && at.isBefore(now)
        })
        offset += page.size
    } while (page.size == 500)
    result
}

/** The person's newest night from a phone's health store that ended in the same seven days, or null.
 *  A night is a sleep entry, never a measurement. */
internal suspend fun readLatestHealthNight(api: ApiService, family: String, member: String, now: Instant): SleepEntryOut? = withTimeout(20_000) {
    val startAt = now.minusSeconds(7 * 24 * 60 * 60)
    // `night_of` is a civil date in the sleeper's zone: ask a day wider, then keep by the wake time.
    val day = now.atZone(java.time.ZoneOffset.UTC).toLocalDate()
    api.sleepEntries(family, member, start = day.minusDays(8).toString(), end = day.plusDays(1).toString())
        // "Apple Health" nights come from the person's iPhone, never from this phone.
        .filter { it.member_id == member && it.source == "health_app" && it.source_app != "Apple Health" }
        .mapNotNull { night -> nightEnd(night)?.let { night to it } }
        .filter { (_, end) -> !end.isBefore(startAt) && end.isBefore(now) }
        .maxByOrNull { it.second }?.first
}

internal fun nightEnd(night: SleepEntryOut): Instant? = night.sleep_end?.let(::sleepInstant)?.let(Instant::ofEpochMilli)

internal fun isSleepLabel(label: String): Boolean = label.lowercase(java.util.Locale.ROOT) in setOf("sleep", "sleep session")

internal fun healthContextMetric(label: String): String? = when (label.lowercase(java.util.Locale.ROOT)) {
        "blood pressure" -> "blood_pressure"
        "heart rate" -> "heart_rate"
        "weight" -> "weight"
        "steps" -> "steps"
        "resting heart rate" -> "other:resting_heart_rate"
        "blood glucose" -> "blood_glucose"
        "oxygen saturation" -> "oxygen_saturation"
        "body temperature" -> "temperature"
        "heart rate variability rmssd" -> "other:hrv"
        "height" -> "height"
        "body fat" -> "other:body_fat"
        "basal metabolic rate" -> "other:bmr"
        "respiratory rate" -> "respiratory_rate"
        "vo₂max" -> "other:vo2max"
        "exercise session" -> "other:exercise"
        "distance" -> "other:distance"
        "total calories burned" -> "other:calories_burned"
        "active calories burned" -> "other:active_calories"
        "floors climbed" -> "other:floors"
        "hydration" -> "other:hydration"
        else -> null
    }

/** Metrics Health Connect stores as one total per day, which grows until the day is over. */
private val DAY_TOTALS = setOf("steps", "other:distance", "other:calories_burned", "other:active_calories", "other:floors", "other:hydration")

/** What a tile says of its latest reading. A day's total names its day, and today's the sync ([syncedAt]) that counted it. */
internal fun healthReadingSummary(reading: MeasurementOut, syncedAt: String?, now: Instant, unread: Boolean = false): String {
    if (unread) return healthReadingSummary(reading, null, now) + ". Couldn't be read in the last sync"
    if (seriesKeyOf(reading) !in DAY_TOTALS) return listOfNotNull(reading.source_app, reading.display()).joinToString(" · ")
    val today = now.atZone(displayZone()).toLocalDate()
    val day = localDayOf(reading.measured_at, displayZone())
    if (day != today) return "${reading.display()} on ${fmtDate(day.toString())}"
    val counted = syncedAt?.let(::measurementInstant)?.atZone(displayZone())?.takeIf { it.toLocalDate() == today }
    return "${reading.display()} today" + (counted?.let { ", as of ${fmtTime(it.toLocalTime())}" } ?: "")
}

internal fun latestHealthReading(label: String, readings: List<MeasurementOut>, member: String?, sourceId: String?): MeasurementOut? {
    if (member == null || sourceId == null) return null
    val metric = healthContextMetric(label) ?: return null
    return readings.asSequence().filter { it.member_id == member && it.source_id == sourceId }
        .filter {
            val key = seriesKeyOf(it)
            key == metric || (metric == "other:resting_heart_rate" && key == "resting_heart_rate")
        }
        .mapNotNull { row -> measurementInstant(row.measured_at)?.let { row to it } }
        .maxByOrNull { it.second }?.first
}
