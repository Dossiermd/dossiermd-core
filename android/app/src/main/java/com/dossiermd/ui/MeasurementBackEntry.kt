package com.dossiermd.ui

import java.net.URLEncoder
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException
import java.time.format.ResolverStyle

// Measurement back-entry — the pure time, progress and import-link rules behind
// "Save & add another" and the day sheet ("Enter several readings").
// TWIN: web/src/lib/measurementBackEntry.ts ↔ iOS UI/MeasurementBackEntry.swift — keep the names,
// the literal vectors (measurementBackEntry.test.ts ↔ MeasurementBackEntryLogicTest.kt ↔
// MeasurementBackEntryLogicTests.swift) and every copy string identical.

/** A reading's time as the person sees it in their account zone, plus the exact instant. */
data class MeasurementEntryTime(val instantMs: Long, val date: String, val time: String, val offsetMinutes: Int)

/** The most rows one day sheet holds. */
const val MAX_DAY_READINGS = 100

const val READING_SAVED_NEXT = "Reading saved. Add the next reading."
const val READING_SAVED_ON_DEVICE = "Saved on this device — waiting to sync."
const val MEASUREMENT_TIME_GAP = "This time doesn't exist in your timezone. Choose another time."
const val MEASUREMENT_OFFSET_REQUIRED = "Choose the time offset for this repeated hour."
const val MEASUREMENT_FUTURE_TIME = "Measurement time can't be in the future."
const val IMPORT_UNAVAILABLE = "File import isn't available here. You can still enter readings above."
fun importForPersonBanner(person: String): String =
    "Importing for $person. Check the preview: the file may contain other measurements."

/** How a create attempt ends: close the editor, or keep it open for the next reading. Frozen with
 *  the attempt, never sent to the server. */
enum class MeasurementSaveDisposition { CLOSE, ANOTHER }

/** The canonical editor's two create layouts: one reading, or a bounded day sheet. */
enum class MeasurementEntryMode { SINGLE, DAY }

private val DATE: DateTimeFormatter = DateTimeFormatter.ofPattern("uuuu-MM-dd").withResolverStyle(ResolverStyle.STRICT)
private val TIME: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm").withResolverStyle(ResolverStyle.STRICT)

private fun project(instantMs: Long, zone: ZoneId): MeasurementEntryTime {
    val instant = Instant.ofEpochMilli(instantMs)
    val wall = LocalDateTime.ofInstant(instant, zone)
    return MeasurementEntryTime(
        instantMs = instantMs,
        date = wall.toLocalDate().format(DATE),
        time = wall.toLocalTime().format(TIME),
        offsetMinutes = Math.round(zone.rules.getOffset(instant).totalSeconds / 60.0).toInt(),
    )
}

/** The next reading's time after a kept-open save: one minute after the saved instant, never
 *  after [nowMs], projected into the account zone. */
fun nextMeasurementTime(savedAtMs: Long, nowMs: Long, zone: ZoneId): MeasurementEntryTime =
    project(minOf(savedAtMs + 60_000L, nowMs), zone)

/** Every instant a wall date + "HH:mm" names in [zone], earliest first: none in a DST gap or for an
 *  invalid date/time, two in a repeated hour. Uses getValidOffsets, never atZone's gap shift. */
fun measurementTimeOptions(date: String, time: String, zone: ZoneId): List<MeasurementEntryTime> {
    if (!Regex("^\\d{4}-\\d{2}-\\d{2}$").matches(date) || !Regex("^\\d{2}:\\d{2}$").matches(time)) return emptyList()
    val wall = try {
        LocalDateTime.of(LocalDate.parse(date, DATE), LocalTime.parse(time, TIME))
    } catch (_: DateTimeParseException) {
        return emptyList()
    }
    return zone.rules.getValidOffsets(wall)
        .map { wall.toInstant(it).toEpochMilli() }
        .distinct()
        .sorted()
        .map { project(it, zone) }
}

/** Why a typed wall time can't be saved yet: no instant (a DST gap or invalid input), or a
 *  repeated hour with no offset chosen. Null when it names one instant. */
fun measurementTimeProblem(candidates: Int, resolved: Boolean): String? = when {
    candidates == 0 -> MEASUREMENT_TIME_GAP
    !resolved -> MEASUREMENT_OFFSET_REQUIRED
    else -> null
}

/** "UTC+01:00" / "UTC-08:00" / "UTC+05:45" — the label of a repeated-hour choice. */
fun utcOffsetLabel(offsetMinutes: Int): String {
    val sign = if (offsetMinutes < 0) "-" else "+"
    val abs = kotlin.math.abs(offsetMinutes)
    return "UTC$sign%02d:%02d".format(abs / 60, abs % 60)
}

/** The day sheet's progress line. Callers pass acknowledged counts only, never transport attempts. */
fun measurementDaySummary(total: Int, confirmed: Int, queued: Int, needsReview: Int = 0): String {
    val noun = if (total == 1) "reading" else "readings"
    val parts = mutableListOf("$confirmed of $total $noun ${if (queued != 0 || needsReview != 0) "confirmed" else "saved"}.")
    if (queued != 0) parts += "$queued saved on this device — waiting to sync."
    if (needsReview != 0) parts += "$needsReview ${if (needsReview == 1) "entry needs" else "entries need"} review."
    val remaining = total - confirmed - queued - needsReview
    if (remaining != 0) parts += "Retry the remaining $remaining."
    return parts.joinToString(" ")
}

/** The file importer route for one person with the series as context (never values or notes). */
/** Spaces are `%20`, never `+`: Navigation's route decoder does not read `+` as a space. */
fun measurementImportPath(memberId: String, seriesKey: String): String {
    fun enc(value: String) = URLEncoder.encode(value, "UTF-8").replace("+", "%20")
    return "import-data?member=${enc(memberId)}&metric=${enc(seriesKey)}"
}

/** The one reading route: the canonical editor in a mode, for a series, with the chart's unit. */
internal const val READING_ROUTE = "person/{memberId}/reading?metric={metric}&mode={mode}&unit={unit}"

/** An empty [unit] is sent as `unit=` (unitless) — only null leaves it out (remembered default). */
internal fun readingRoute(memberId: String, seriesKey: String, mode: MeasurementEntryMode, unit: String?): String {
    fun enc(value: String) = URLEncoder.encode(value, "UTF-8").replace("+", "%20")
    val query = buildList {
        add("metric=${enc(seriesKey)}")
        add("mode=${if (mode == MeasurementEntryMode.DAY) "day" else "single"}")
        unit?.let { add("unit=${enc(it)}") }
    }
    return "person/$memberId/reading?" + query.joinToString("&")
}
