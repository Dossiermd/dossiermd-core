package com.dossiermd.data.offline

import com.dossiermd.data.ApiService
import com.dossiermd.data.AppGson
import com.dossiermd.data.HISTORY_MAX_BYTES
import com.dossiermd.data.HISTORY_MAX_ROWS
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.PrivateOmitted
import com.dossiermd.ui.collectAllRecords

// TWIN: iOS Data/Offline/RecordsSnapshot.swift. Internal read metadata, never an API DTO.

/** The stored records of a family, newest first. [complete] is false when they stop at the copy's
 *  size limit: older records are then missing, so the copy can't show that something isn't recorded.
 *  [people_left_out] is never stored: [withoutPeople] sets it when it took a refused person's rows out. */
internal data class RecordsSnapshot(val rows: List<RecordOut>, val complete: Boolean, val people_left_out: Boolean? = null)

/** Every record of the family, read page by page, up to the limits a history read has. */
internal suspend fun fetchRecordsSnapshot(api: ApiService, familyId: String): RecordsSnapshot {
    var bytes = 0L
    var complete = true
    val rows = collectAllRecords(
        ALL_RECORDS_PAGE,
        leftOutAnswers = { PrivateOmitted.answers("records", null) },
        enough = { records ->
            (records >= HISTORY_MAX_ROWS || bytes >= HISTORY_MAX_BYTES).also { if (it) complete = false }
        },
    ) { limit, offset ->
        api.records(familyId, limit = limit, offset = offset).also {
            if (offset == 0) bytes = 0
            bytes += AppGson.toJson(it).toByteArray(Charsets.UTF_8).size
        }
    }
    return RecordsSnapshot(rows, complete)
}
