package com.dossiermd.ui

import com.dossiermd.data.ApiService
import com.dossiermd.data.RecordOut
import com.dossiermd.data.offline.ALL_RECORDS_PAGE
import kotlinx.coroutines.ensureActive

/* The records endpoint has a 2,000-row default cap: only explicit paging establishes completeness.
 * TWINS: web `web/src/lib/allRecords.ts` ↔ iOS `Data/AllRecords.swift`. */

/** Reads pages until a short one. Any page that fails fails the whole read, so a part of the list is
 *  never handed out as all of it. Each page starts on the last row of the one before: when that row has
 *  moved, a deletion may have pushed another out of sight, and the read starts again. The caller bounds
 *  the traversal with one deadline. */
internal suspend fun collectAllRecords(
    pageSize: Int,
    owner: FeatureReadOwner? = null,
    readPage: suspend (limit: Int, offset: Int) -> List<RecordOut>,
): List<RecordOut> {
    val records = linkedMapOf<String, RecordOut>()
    var offset = 0
    var restarts = 0
    while (true) {
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        owner?.assertCurrent()
        val page = readPage(pageSize, offset)
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        owner?.assertCurrent()
        if (offset > 0 && page.firstOrNull()?.id !in records) {
            if (++restarts > 2) throw java.io.IOException("Records changed while they were being read")
            records.clear()
            offset = 0
            continue
        }
        page.forEach { records[it.id] = it }
        if (page.size < pageSize) return records.values.toList()
        offset += page.size - 1
    }
}

/** Every record of the family, live only. */
internal suspend fun readFamilyRecords(repo: com.dossiermd.data.DossierMDRepository, familyId: String, owner: FeatureReadOwner? = null): List<RecordOut> =
    if (OfflineState.shortCircuit) throw java.io.IOException("Complete family records are unavailable offline") else
    kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.READ_DEADLINE_MS) {
        collectAllRecords(500, owner) { limit, offset -> repo.rawApi.records(familyId, limit = limit, offset = offset) }
    }

/** Every record of one person; a saved copy answers only when it is sure to hold them all
 *  ([com.dossiermd.data.offline.IncompleteSavedCopyException]). */
internal suspend fun readPersonRecords(api: ApiService, familyId: String, memberId: String): List<RecordOut> =
    collectAllRecords(ALL_RECORDS_PAGE) { limit, offset -> api.records(familyId, memberId, limit, offset) }

/** The same, or the saved copy that may have lost its oldest rows, for a screen that claims no absence. */
internal suspend fun readPersonRecordsOrSaved(api: ApiService, familyId: String, memberId: String): List<RecordOut> =
    try {
        readPersonRecords(api, familyId, memberId)
    } catch (_: com.dossiermd.data.offline.IncompleteSavedCopyException) {
        api.records(familyId, memberId)
    }
