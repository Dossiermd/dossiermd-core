package com.dossiermd.data.offline

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.dossiermd.data.AppGson
import com.dossiermd.data.FoodEntryOut
import com.google.gson.JsonParser
import java.io.IOException

// TWIN: iOS Data/Offline/FoodSnapshot.swift. Internal read metadata, never an API DTO.

/** The stored food diary: every person's entries for the days [start]..[end], both inclusive. The
 *  bounds belong to the fetch, so a day outside them is unknown, never empty.
 *  [fetched_at] is when the fetch was SENT (epoch ms). [edits] are already in [rows]. */
internal data class FoodSnapshot(
    val rows: List<FoodEntryOut>, val start: String, val end: String, val fetched_at: Long, val edits: List<FoodEdit>? = null,
) {
    fun with(edit: FoodEdit): FoodSnapshot {
        val inside = edit.copy(added = edit.added.filter { it.logged_on in start..end })
        return copy(rows = rows.with(listOf(inside)), edits = edits.orEmpty() + inside)
    }
}

/** A delete or batch DossierMD confirmed at [at] (epoch ms). An answer sent before it does not know of it. */
data class FoodEdit(val at: Long, val removed: String? = null, val added: List<FoodEntryOut> = emptyList())

internal fun List<FoodEntryOut>.with(edits: List<FoodEdit>): List<FoodEntryOut> = edits.fold(this) { rows, edit ->
    val ids = edit.added.map { it.id }.toSet()
    rows.filterNot { it.id == edit.removed || it.id in ids } + edit.added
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
    /** What was confirmed since the saved copy was read; already in [rows]. */
    val edits: List<FoodEdit> = emptyList(),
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
    AppGson.fromJson(value, FoodSnapshot::class.java).takeIf { it.fetched_at > 0 }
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
    private var edits = emptyList<FoodEdit>()
    // Observable: the screen's own answer does not change when this arrives.
    private var saved by mutableStateOf<FoodHistoryRead?>(null)

    /** As [PendingProjection.baseline]: a live answer may already hold a capture that has no server
     *  identity yet, so the last answer stays. A saved copy older than that answer never replaces it:
     *  only its edits are taken. An answer dated ahead of the clock (the clock was moved back) never
     *  blocks a new one. */
    fun adopt(incoming: FoodHistoryRead?, awaitingIdentity: Boolean, failed: Boolean = false): FoodHistoryRead? {
        if (failed) read = null
        else if (!awaitingIdentity && incoming != null) {
            take(incoming)
            // A saved copy that reaches less far back never cuts a longer answer short.
            saved?.let { take(it, whole = it.start <= incoming.start) }
        }
        return read?.let { answer ->
            answer.copy(rows = answer.rows.with(edits.filter { it.at > answer.asOf }).filterNot { it.id in removed })
        }
    }

    private fun take(answer: FoodHistoryRead, whole: Boolean = true) {
        val current = read
        if (current == null || (whole && (answer.asOf >= current.asOf || current.asOf > System.currentTimeMillis()))) read = answer
        else if (answer.edits.isNotEmpty()) edits = answer.edits
    }

    /** A screen keeps its last live answer when a refresh ends at the saved copy, which can be the
     *  later of the two or know of a later delete or batch, so it hands every answer over here. */
    fun offer(answer: FoodHistoryRead) {
        if (answer.savedAt != null && answer.asOf <= System.currentTimeMillis()) saved = answer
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
