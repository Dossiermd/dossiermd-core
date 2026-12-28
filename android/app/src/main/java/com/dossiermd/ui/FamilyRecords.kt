package com.dossiermd.ui

import com.dossiermd.data.ApiService
import com.dossiermd.data.RecordOut
import com.dossiermd.data.offline.ALL_RECORDS_PAGE
import kotlinx.coroutines.ensureActive

/* The records endpoint has a 2,000-row default cap: only explicit paging establishes completeness.
 * TWINS: web `web/src/lib/allRecords.ts` ↔ iOS `Data/AllRecords.swift`. */

/** The rows kept moving under the read. DossierMD answered every page, so this is no lost connection (an
 *  IOException): the app stays online and no saved copy answers. TWIN: iOS `RecordsChangedError`. */
internal class RecordsChangedException : Exception("Records changed while they were being read")

/** Reads pages until a short one. Any page that fails fails the whole read, so a part of the list is
 *  never handed out as all of it. Each page starts on the last row of the one before: when that row has
 *  moved, a deletion may have pushed another out of sight, and the read starts again. The caller bounds
 *  the traversal with one deadline. A page that left private entries out, so that
 *  [leftOutAnswers] rose, can be short, or empty, without being the last, and may lack that row: then the
 *  page before is read once more, and a row on it that is new means the rows moved. */
internal suspend fun collectAllRecords(
    pageSize: Int,
    owner: FeatureReadOwner? = null,
    leftOutAnswers: () -> Int = { 0 },
    // Ends the read early, once that many records are in. The phones' saved copy has a size limit.
    enough: (Int) -> Boolean = { false },
    readPage: suspend (limit: Int, offset: Int) -> List<RecordOut>,
): List<RecordOut> {
    val records = linkedMapOf<String, RecordOut>()
    var offset = 0
    var restarts = 0
    var shortBefore = false
    while (true) {
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        owner?.assertCurrent()
        val answers = leftOutAnswers()
        val page = readPage(pageSize, offset)
        val short = leftOutAnswers() != answers
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        owner?.assertCurrent()
        val joins = offset == 0 || (page.isNotEmpty() && page.first().id in records)
        page.forEach { records[it.id] = it }
        if (!joins && (!(short || shortBefore) || readPage(pageSize, offset - (pageSize - 1)).any { it.id !in records })) {
            if (++restarts > 2) throw RecordsChangedException()
            records.clear()
            offset = 0
            shortBefore = false
            continue
        }
        if ((page.size < pageSize && !short) || enough(records.size)) return records.values.toList()
        offset += pageSize - 1
        shortBefore = short
    }
}

/** Every record of the family, live only. */
internal suspend fun readFamilyRecords(repo: com.dossiermd.data.DossierMDRepository, familyId: String, owner: FeatureReadOwner? = null): List<RecordOut> =
    if (OfflineState.shortCircuit) throw java.io.IOException("Complete family records are unavailable offline") else
    kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.READ_DEADLINE_MS) {
        collectAllRecords(500, owner, { PrivateOmitted.answers("records", null) }) { limit, offset -> repo.rawApi.records(familyId, limit = limit, offset = offset) }
    }

internal suspend fun allRecordPages(api: ApiService, familyId: String, memberId: String?): List<RecordOut> =
    collectAllRecords(ALL_RECORDS_PAGE, leftOutAnswers = { PrivateOmitted.answers("records", memberId) }) { limit, offset -> api.records(familyId, memberId, limit, offset) }

/** Every record of one person, or of the whole family; a saved copy answers only when it is sure to hold
 *  them all ([com.dossiermd.data.offline.IncompleteSavedCopyException]). */
internal suspend fun readPersonRecords(api: ApiService, familyId: String, memberId: String?): List<RecordOut> =
    if (api is com.dossiermd.data.offline.OfflineFallbackApi) api.allRecords(familyId, memberId) else allRecordPages(api, familyId, memberId)

/** Every record, or a saved copy that may have lost its oldest rows. [complete] is false only for that
 *  copy: a screen may show it, and may not state an absence from it. [live] is false for any saved copy,
 *  which can be older than a record, and for an answer without its private entries. TWIN: iOS `RecordsRead`. */
internal data class RecordsRead(val rows: List<RecordOut>, val complete: Boolean, val live: Boolean = true)

internal suspend fun readRecordsOrSaved(api: ApiService, familyId: String, memberId: String?): RecordsRead {
    val observation = kotlinx.coroutines.currentCoroutineContext()[ReadObservation] ?: ReadObservation()
    val leftOut = PrivateOmitted.answers("records", memberId)
    return kotlinx.coroutines.withContext(observation) {
        try {
            val rows = readPersonRecords(api, familyId, memberId)
            RecordsRead(rows, complete = true, live = observation.failure == null && PrivateOmitted.answers("records", memberId) == leftOut)
        } catch (_: com.dossiermd.data.offline.IncompleteSavedCopyException) {
            RecordsRead(api.records(familyId, memberId), complete = false, live = false)
        }
    }
}
