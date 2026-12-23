package com.dossiermd.data.offline

import com.dossiermd.data.FoodEntryOut
import com.google.gson.Gson
import com.google.gson.JsonParser

// TWIN: iOS Data/Offline/FoodSnapshot.swift. Internal read metadata, never an API DTO.

/** The stored food diary: every person's entries for the days [start]..[end], both inclusive. The
 *  bounds belong to the fetch, so a day outside them is unknown, never empty.
 *  [fetched_at] is when the fetch was SENT (epoch ms). */
internal data class FoodSnapshot(val rows: List<FoodEntryOut>, val start: String, val end: String, val fetched_at: Long)

/**
 * One answer to a food diary read, complete for the days from [start] to the end that was asked for.
 * [start] is later than the start asked for when the saved copy holds only the later days.
 */
data class FoodHistoryRead(
    val rows: List<FoodEntryOut>,
    val start: String,
    /** When the read behind these rows was sent (epoch ms). */
    val asOf: Long,
    /** When the saved copy that answered was stored (epoch ms); null for a live answer. */
    val savedAt: Long? = null,
)

/** Null when the stored copy cannot be read as a food snapshot. */
internal fun foodSnapshot(json: String): FoodSnapshot? = runCatching {
    val value = JsonParser.parseString(json).asJsonObject
    require(value["rows"].isJsonArray && value["start"].asString.isNotEmpty() && value["end"].asString.isNotEmpty())
    Gson().fromJson(value, FoodSnapshot::class.java).takeIf { it.fetched_at > 0 }
}.getOrNull()

/** The captures already confirmed when [read] was sent. One whose row is not in it was deleted since. */
internal fun answeredBy(read: FoodHistoryRead?, writes: List<OfflineQueue.PendingWrite>): Set<String> =
    if (read == null) emptySet()
    else writes.filter { it.confirmedId != null && (it.acknowledgedAtEpochMs ?: Long.MAX_VALUE) < read.asOf }
        .map { it.idempotencyKey }.toSet()

/** Whether [read] may already hold the row of this capture, whose own answer never came back. A
 *  saved copy cannot hold one that was never sent, or that was captured after the copy was stored. */
internal fun OfflineQueue.PendingWrite.mayBeIn(read: FoodHistoryRead?): Boolean {
    val savedAt = read?.savedAt ?: return true
    return lastObservedAtEpochMs != null && capturedAtEpochMs <= savedAt
}
