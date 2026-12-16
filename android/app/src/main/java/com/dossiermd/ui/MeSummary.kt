package com.dossiermd.ui

import com.dossiermd.data.*
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.withTimeoutOrNull
import com.dossiermd.data.offline.OfflinePolicy
import java.time.LocalDate

/** Me must never silently substitute another household member for the signed-in person. */
internal fun meProfile(members: List<MemberDto>, userId: String): MemberDto? =
    members.firstOrNull { it.user_id == userId } ?: members.firstOrNull { it.is_self }

/** Exact raw inputs for the 30-day readiness baseline PLUS its scored day. No row cap or
 * max_points: daily means, baseline spread and resilience must never use decimated readings.
 * UTC boundaries match the readiness twin's ISO-date grouping of measured_at. */
internal suspend fun loadMeSummaryReadings(repo: DossierMDRepository, fid: String, mid: String, today: LocalDate): List<MeasurementOut> = coroutineScope {
    if (OfflineState.shortCircuit) throw java.io.IOException("Exact health summary is unavailable offline")
    listOf("weight", "resting_heart_rate", "hrv", "other").map { type -> async {
        // The offline vault's generic measurement cache is decimated; it cannot answer an
        // exact analytics query. Fail this input rather than reinterpret that cache as raw.
        val rows = withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) { measurementRequestBounds(start = today.minusDays(BASELINE_WINDOW_DAYS.toLong()).atStartOfDay(java.time.ZoneOffset.UTC).toInstant().toString(), end = today.plusDays(1).atStartOfDay(java.time.ZoneOffset.UTC).toInstant().toString(), tz = "UTC").let { measurementBounds -> repo.rawApi.measurements(fid, mid, metricType = type,
            start = measurementBounds.start,
            end = measurementBounds.end, tz = measurementBounds.tz) } } ?: throw java.io.IOException("Health summary timed out")
        rows.filter { seriesKeyOf(it) in setOf("weight", "resting_heart_rate", "hrv") }
    } }.awaitAll().flatten().distinctBy { it.id }
}

internal data class MeVital(val key: String, val label: String, val value: String, val unit: String, val points: List<Double>, val tone: Tone)

/** Readings show the signed-in account's display unit ([measurementForAccount]); the readiness
 * inputs ([loadMeSummaryReadings]) stay canonical for computation. */
internal fun meVitals(readings: List<MeasurementOut>, sleep: List<SleepEntryOut>, today: LocalDate, me: Me? = null): List<MeVital> {
    fun reading(key: String, label: String, defaultUnit: String, tone: Tone): MeVital {
        val rows = readings.filter { seriesKeyOf(it) == key }.sortedBy { measuredMillis(it.measured_at) }
        val comparable = rows.mapNotNull { measurementForAccount(it, me) }
        val latest = rows.maxByOrNull { measuredMillis(it.measured_at) }?.let { measurementForAccount(it, me) }
        return MeVital(key, label, latest?.value?.let { fmtReadingValue(it) } ?: "—", latest?.unit ?: accountDisplayUnit(key, me) ?: defaultUnit, comparable.map { it.value }, tone)
    }
    val nights = sleep.filter { it.night_of in today.minusDays(6).toString()..today.toString() }
        .groupBy { it.night_of }.toSortedMap().values.mapNotNull { rows ->
            rows.mapNotNull { it.duration_min }.takeIf { it.isNotEmpty() }?.average()
        }
    return listOf(reading("weight", "Weight", "kg", Tone.TEAL),
        reading("resting_heart_rate", "Resting HR", "bpm", Tone.SAGE),
        MeVital("sleep", "Sleep", fmtDuration(nights.takeIf { it.isNotEmpty() }?.average()), "avg", nights, Tone.OCHRE))
}
