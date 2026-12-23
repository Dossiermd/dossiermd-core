package com.dossiermd.data.offline

import com.dossiermd.data.FoodEntryOut
import com.google.gson.Gson
import com.google.gson.JsonParser
import java.io.IOException

// TWIN: iOS Data/Offline/FoodSnapshot.swift. Internal read metadata, never an API DTO.

/** The stored food diary: every person's entries for the days [start]..[end], both inclusive. The
 *  bounds belong to the fetch, so a day outside them is unknown, never empty.
 *  [fetched_at] is when the fetch was SENT, [edited_at] when a delete or batch DossierMD confirmed was
 *  last applied to the rows since (epoch ms). */
internal data class FoodSnapshot(
    val rows: List<FoodEntryOut>, val start: String, val end: String, val fetched_at: Long, val edited_at: Long? = null,
) {
    /** Any answer sent before this knows less than these rows do. */
    val version: Long get() = maxOf(fetched_at, edited_at ?: 0)
}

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
    /** [FoodSnapshot.version] of a saved copy: an edited one is newer than its fetch. */
    val version: Long = asOf,
) {
    /** For a surface that shows the whole window: these rows, or the failed read they are when the
     *  saved copy does not go back to [day]. */
    fun requireFrom(day: String): FoodHistoryRead =
        if (start <= day) this else throw IOException("No saved food is available for all of these days")
}

/** Null when the stored copy cannot be read as a food snapshot. */
internal fun foodSnapshot(json: String): FoodSnapshot? = runCatching {
    val value = JsonParser.parseString(json).asJsonObject
    require(value["rows"].isJsonArray && value["start"].asString.isNotEmpty() && value["end"].asString.isNotEmpty())
    Gson().fromJson(value, FoodSnapshot::class.java).takeIf { it.fetched_at > 0 }
}.getOrNull()

/** Whether [read] may already hold the row of this capture, whose own answer never came back. A
 *  saved copy cannot hold one that was never sent, or that was captured after the copy was stored. */
internal fun OfflineQueue.PendingWrite.mayBeIn(read: FoodHistoryRead?): Boolean {
    val savedAt = read?.savedAt ?: return true
    return lastObservedAtEpochMs != null && capturedAtEpochMs <= savedAt
}

/** The newest answer a food diary screen has, with the captures that answer does not hold yet. One
 *  per person and day (Android) or window (iOS). TWIN: iOS FoodSnapshot.swift FoodProjection. */
internal class FoodProjection {
    private var read: FoodHistoryRead? = null
    private var held = emptyMap<String, OfflineQueue.PendingWrite>()
    private val removed = mutableSetOf<String>()

    /** As [PendingProjection.baseline]: a live answer may already hold a capture that has no server
     *  identity yet, so the last answer stays. A saved copy older than that answer never replaces it.
     *  An answer dated ahead of the clock (the clock was moved back) never blocks a new one. */
    fun adopt(incoming: FoodHistoryRead?, awaitingIdentity: Boolean, failed: Boolean = false): FoodHistoryRead? {
        if (failed) read = null
        else if (!awaitingIdentity && incoming != null && incoming.version >= (read?.version?.takeIf { it <= System.currentTimeMillis() } ?: 0)) read = incoming
        return read?.let { answer -> answer.copy(rows = answer.rows.filterNot { it.id in removed }) }
    }

    /** The captures to add to the adopted answer. A confirmed one stays after its receipt has left
     *  the queue, until an answer holds its row or was sent after the confirmation. */
    fun waiting(writes: List<OfflineQueue.PendingWrite>): List<OfflineQueue.PendingWrite> {
        held = held.filterValues { it.confirmedId != null } + writes.associateBy { it.idempotencyKey }
        return held.values.filter { it.confirmedId !in removed && it.isMissingFrom(read) }
    }

    /** The person removed this row and DossierMD confirmed it. */
    fun remove(id: String) { removed += id }
}

/** Whether [read] leaves this capture out. One confirmed before the read was sent, whose row is not
 *  in it, was deleted since. */
internal fun OfflineQueue.PendingWrite.isMissingFrom(read: FoodHistoryRead?): Boolean =
    confirmedId == null || read == null ||
        (read.rows.none { it.id == confirmedId } && (acknowledgedAtEpochMs ?: Long.MAX_VALUE) >= read.asOf)
