package com.dossiermd.ui

import com.dossiermd.data.RecordOut
import kotlinx.coroutines.ensureActive

/** The records endpoint has a 2,000-row default cap: only explicit paging establishes completeness.
 * Keep the entire traversal inside one existing read deadline; failure yields no complete claim. */
internal suspend fun readFamilyRecords(repo: com.dossiermd.data.DossierMDRepository, familyId: String, owner: FeatureReadOwner? = null): List<RecordOut> =
    if (OfflineState.shortCircuit) throw java.io.IOException("Complete family records are unavailable offline") else
    kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.READ_DEADLINE_MS) {
        val records = linkedMapOf<String, RecordOut>()
        var offset = 0
        while (true) {
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            owner?.assertCurrent()
            val page = repo.rawApi.records(familyId, limit = 500, offset = offset)
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            owner?.assertCurrent()
            page.forEach { records[it.id] = it }
            offset += 500
            // A page that left private entries out is short without being the last.
            if (page.isEmpty() || (page.size < 500 && !PrivateOmitted.has(listOf("records"), null))) break
        }
        records.values.toList()
    }
