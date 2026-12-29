package com.dossiermd.data.offline

import com.google.gson.JsonParser
import java.time.Instant
import java.time.OffsetDateTime
import retrofit2.HttpException
import retrofit2.Response

// TWIN: iOS Data/Offline/ReadingClock.swift ↔ web/src/lib/readingClock.ts and components/AddMeasurementDialog.tsx.

/** The refusal of a time that is still in the future once it can't be put right. */
internal const val READING_CLOCK_AHEAD = "This time is in the future. Check the date and time set on this device."

/** True for the 422 body that refuses exactly a reading's `measured_at`, which stored nothing. */
internal fun refusedAsFuture(body: String?): Boolean = body != null && runCatching {
    JsonParser.parseString(body).asJsonObject["detail"].asJsonArray.any { entry ->
        val loc = entry.asJsonObject["loc"].asJsonArray
        loc.size() == 2 && loc[0].asString == "body" && loc[1].asString == "measured_at"
    }
}.getOrDefault(false)

/** DossierMD's own clock when [response] is its JSON refusal of a reading's time, else null. The
 *  error body stays readable. */
internal fun futureReadingServerMs(response: Response<*>): Long? {
    if (!OfflinePolicy.isApiRejection(HttpException(response), setOf(422))) return null
    if (!refusedAsFuture(response.errorBody()?.source()?.peek()?.readUtf8())) return null
    return response.headers().getDate("Date")?.time
}

/**
 * When a reading refused as future was really taken: DossierMD's own time, less the [elapsedMs] since
 * the reading was captured and the time the form was open before that. Never the time it was sent,
 * however long it waited. Null when the time was typed in, was already put right, or the reading's
 * age is not known ([elapsedMs] null, or the clock was set back between taking and capturing it). TWIN: web AddMeasurementDialog (its corrected time).
 */
internal fun readingTimePutRight(entry: OfflineQueue.PendingWrite, elapsedMs: Long?, serverMs: Long): String? {
    if (!entry.takenNow || entry.timePutRight != null || elapsedMs == null) return null
    val measured = runCatching {
        OffsetDateTime.parse(JsonParser.parseString(entry.bodyJson).asJsonObject["measured_at"].asString).toInstant().toEpochMilli()
    }.getOrNull() ?: return null
    val formOpenMs = entry.capturedAtEpochMs - measured
    return if (formOpenMs < 0) null else Instant.ofEpochMilli(serverMs - elapsedMs - formOpenMs).toString()
}

/**
 * The time a log that belongs to a day (water, a self-rated scale: `hydrationMeasuredAt`) takes once
 * refused as future: DossierMD's own, while that is still on the log's day. Null for any other entry,
 * and when the day has not begun yet by DossierMD's clock. TWIN: web `dayLogSender`.
 */
internal fun dayTimePutRight(entry: OfflineQueue.PendingWrite, serverMs: Long): String? =
    if (entry.timePutRight != null || entry.dayStartMs == null || serverMs < entry.dayStartMs) null
    else Instant.ofEpochMilli(serverMs).toString()
