package com.dossiermd.data.offline

import com.dossiermd.data.*
import com.dossiermd.ui.MeasurementWindow
import com.dossiermd.ui.TimeRangeSel
import com.dossiermd.ui.measurementFetchBounds
import com.dossiermd.ui.measurementContains
import com.google.gson.Gson
import java.time.Instant

// TWIN: iOS Data/Offline/PendingProjection.swift.
internal val VAULTED_CAPTURE_KINDS = setOf("measurement", "supplement_intake", "sleep", "dose", "journal_entry", "newborn_log", "episode", "checkin", "stand_test", "cycle_log", "pregnancy_log", "food_entry", "meal_preset_log")

class PendingProjection<T> {
    private var saved: List<T>? = null

    // A GET can see a committed row before its POST receipt arrives. Until the capture has
    // a server identity, keep the last known baseline; content matching cannot distinguish cups.
    fun baseline(incoming: List<T>?, awaitingIdentity: Boolean, failed: Boolean = false): List<T>? {
        if (failed) saved = null
        else if (!awaitingIdentity && incoming != null) saved = incoming
        return saved
    }

    private var held = emptyMap<String, OfflineQueue.PendingWrite>()
    private val reconciled = mutableSetOf<String>()

    /** [answered]: captures already confirmed when the read behind [savedIds] was sent. When their
     *  row is not in that read, it was deleted since. */
    fun update(writes: List<OfflineQueue.PendingWrite>, savedIds: Set<String>, answered: Set<String> = emptySet(),
        matchesRead: (OfflineQueue.PendingWrite) -> Boolean = { true }): List<OfflineQueue.PendingWrite> {
        // A confirmed receipt removed by the vault sweep stays in the displayed model until
        // this read sees its server row. A discarded/unconfirmed capture does not stay.
        val next = held.filterValues { it.confirmedId != null } + writes.associateBy { it.idempotencyKey }
        next.values.filter { it.confirmedId != null && if (it.confirmedId in savedIds) matchesRead(it) else it.idempotencyKey in answered }.forEach { reconciled += it.idempotencyKey }
        held = next.filterKeys { it !in reconciled }
        return held.values.toList()
    }
}

private inline fun <reified T> body(write: OfflineQueue.PendingWrite): T? =
    runCatching { Gson().fromJson(write.bodyJson, T::class.java) }.getOrNull()

// TWIN: iOS Data/Offline/PendingProjection.swift doseChangeCaptures.
fun doseChangeCaptures(writes: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<OfflineQueue.PendingWrite> =
    writes.filter { write ->
        write.familyId == familyId && write.kind == "episode" &&
            body<EpisodeCreate>(write)?.let { it.member_id == memberId && it.kind == "dose_change" } == true
    }

fun projectHydration(saved: List<MeasurementOut>, writes: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String, day: String, window: MeasurementWindow = measurementFetchBounds(TimeRangeSel("custom", day, day))): List<MeasurementOut> {
    val ids = saved.map { it.id }.toSet()
    return saved + writes.distinctBy { it.idempotencyKey }.mapNotNull { write ->
        if (write.familyId != familyId || write.kind != "measurement" || write.failureStatus != null || write.confirmedId in ids) return@mapNotNull null
        val b = body<MeasurementCreate>(write) ?: return@mapNotNull null
        if (b.member_id != memberId || b.custom_metric != "hydration" || b.measured_at?.let { measurementContains(it, window) } != true) return@mapNotNull null
        MeasurementOut("pending:${write.idempotencyKey}", b.member_id, b.metric_type, b.unit,
            b.measured_at!!, b.value, b.value2, b.notes, b.source ?: "manual", custom_metric = b.custom_metric)
    }
}

fun projectSleep(saved: List<SleepEntryOut>, writes: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<SleepEntryOut> {
    val ids = saved.map { it.id }.toSet()
    val nights = saved.map { it.night_of }.toSet()
    return saved + writes.distinctBy { it.idempotencyKey }.mapNotNull { write ->
        if (write.familyId != familyId || write.kind != "sleep" || write.failureStatus != null || write.confirmedId in ids) return@mapNotNull null
        val b = body<SleepEntryCreate>(write) ?: return@mapNotNull null
        if (b.member_id != memberId || b.night_of in nights) return@mapNotNull null
        // TWIN: iOS PendingProjection.swift; clocks establish in-bed time only.
        val pending = SleepEntryOut("pending:${write.idempotencyKey}", b.member_id, b.night_of, b.source, b.sleep_start,
            b.sleep_end, b.duration_min, b.quality, b.awakenings, b.nocturia, b.latency_min, b.journal, b.tz_offset_min, b.stages,
            source_app = b.source_app, duration_basis = b.duration_basis ?: "unknown")
        pending.copy(in_bed_min = com.dossiermd.ui.inBedMinutes(pending))

    }.distinctBy { it.night_of }
}

/** Revisions are the server's UTC timestamps, whose fraction is left out when it is zero, so they
 *  compare as text without the zone. TWIN: iOS Data/Offline/PendingProjection.swift. */
internal fun isNewerRevision(revision: String?, than: String?): Boolean {
    fun order(r: String) = r.removeSuffix("Z").removeSuffix("+00:00")
    return revision != null && (than == null || order(revision) > order(than))
}

// TWIN: iOS Data/Offline/PendingProjection.swift journalCaptureMatchesRead.
internal fun journalCaptureMatchesRead(write: com.dossiermd.data.offline.OfflineQueue.PendingWrite,
    saved: List<JournalEntryOut>, writes: List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>): Boolean {
    fun body(w: com.dossiermd.data.offline.OfflineQueue.PendingWrite) =
        runCatching { com.google.gson.Gson().fromJson(w.bodyJson, com.dossiermd.data.JournalEntryUpsert::class.java) }.getOrNull()
    val b = body(write) ?: return false
    val sameDay = writes.filter { w -> w.familyId == write.familyId && w.kind == "journal_entry" && w.failureStatus == null &&
        body(w)?.let { it.member_id == b.member_id && it.entry_date == b.entry_date } == true
    }.sortedBy { it.capturedAtEpochMs }
    val index = sameDay.indexOfFirst { it.idempotencyKey == write.idempotencyKey }
    if (index < 0) return false
    return sameDay.drop(index).any { candidate ->
        val capture = body(candidate) ?: return@any false
        saved.any { row -> row.id == candidate.confirmedId && row.member_id == capture.member_id &&
            row.entry_date == capture.entry_date &&
            // A saved entry newer than the one this save replaced is this save, or later. An older
            // one is an offline copy from before it.
            (isNewerRevision(row.updated_at, capture.expected_updated_at) ||
            (row.text == capture.text || (!capture.encrypted_text.isNullOrEmpty() && row.encrypted_text == capture.encrypted_text)) &&
            row.mood == capture.mood &&
            row.tags == capture.tags && row.record_ids == capture.record_ids) }
    }
}
